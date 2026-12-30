"""Reply style: the presets, Custom with its bounds, and what the model is actually asked for."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from ai_engineer_lab.api import routes
from ai_engineer_lab.api.routes import ChatRequest
from ai_engineer_lab.core.reply_style import (
    PRESETS,
    CustomStyle,
    ReplyStyle,
    resolve_style,
)

pytestmark = pytest.mark.unit

SETTINGS = SimpleNamespace(
    llm_model="model-a",
    llm_endpoints=["model-a"],
    mlflow_tracking_uri="http://mlflow",
    guardrails_mode="enforce",
    guardrails_output_pii="redact",
)


# ── the styles themselves ────────────────────────────────────────────────────


def test_there_are_three_presets_and_each_sets_a_temperature_and_a_length_and_never_top_p() -> None:
    assert set(PRESETS) == {"precise", "balanced", "creative"}
    for preset in PRESETS.values():
        assert preset.temperature is not None and preset.max_tokens is not None
        assert preset.top_p is None  # some providers refuse temperature and top p together


def test_the_presets_run_from_consistent_to_varied() -> None:
    assert (
        PRESETS["precise"].temperature
        < PRESETS["balanced"].temperature
        < PRESETS["creative"].temperature
    )  # type: ignore[operator]


def test_precise_asks_for_brevity_in_words_and_balanced_asks_for_nothing() -> None:
    assert "concisely" in (PRESETS["precise"].instruction or "")
    assert PRESETS["balanced"].instruction is None


def test_only_what_is_set_is_sent() -> None:
    assert ReplyStyle("custom").kwargs() == {}
    assert ReplyStyle("custom", temperature=0.0).kwargs() == {
        "temperature": 0.0
    }  # zero is a value, not "unset"
    assert PRESETS["balanced"].kwargs() == {"temperature": 0.8, "max_tokens": 2048}


def test_no_style_resolves_to_nothing_and_a_preset_to_itself() -> None:
    assert resolve_style(None, None, max_output_tokens=4096) is None
    assert resolve_style("precise", None, max_output_tokens=4096) is PRESETS["precise"]


def test_custom_uses_exactly_what_was_set_and_holds_the_length_to_the_cap() -> None:
    own = CustomStyle(temperature=0.3, top_p=0.9, max_tokens=8000)

    style = resolve_style("custom", own, max_output_tokens=4096)

    assert style is not None
    assert (style.temperature, style.top_p, style.max_tokens) == (0.3, 0.9, 4096)
    assert (
        resolve_style("custom", None, max_output_tokens=4096).kwargs() == {}
    )  # Custom with nothing set: the defaults


@pytest.mark.parametrize(
    "bad",
    [
        {"temperature": 2.5},
        {"temperature": -0.1},
        {"top_p": 0.0},
        {"top_p": 1.2},
        {"max_tokens": 5},
        {"max_tokens": 10**6},
        {"top_k": 40},  # not a setting we pass on
    ],
)
def test_custom_values_outside_their_range_are_refused(bad) -> None:
    with pytest.raises(ValidationError):
        CustomStyle(**bad)


def test_two_styles_never_share_a_cache_entry() -> None:
    keys = {PRESETS[name].cache_key() for name in PRESETS} | {
        ReplyStyle("custom", temperature=0.7, max_tokens=2048).cache_key()
    }
    assert len(keys) == 4


def test_only_the_presets_that_should_repeat_are_cached() -> None:
    assert PRESETS["precise"].cacheable and PRESETS["balanced"].cacheable
    assert not PRESETS["creative"].cacheable
    assert not ReplyStyle("custom", temperature=0.2).cacheable


# ── the request ──────────────────────────────────────────────────────────────


def test_a_request_with_no_style_is_unchanged() -> None:
    request = ChatRequest(question="hi")

    assert request.style is None and request.custom is None


def test_custom_settings_only_go_with_the_custom_style() -> None:
    assert (
        ChatRequest(question="hi", style="custom", custom={"temperature": 0.4}).custom.temperature
        == 0.4
    )  # type: ignore[union-attr]
    with pytest.raises(ValidationError):
        ChatRequest(question="hi", style="precise", custom={"temperature": 0.4})
    with pytest.raises(ValidationError):
        ChatRequest(question="hi", custom={"temperature": 0.4})


def test_an_unknown_style_is_refused() -> None:
    with pytest.raises(ValidationError):
        ChatRequest(question="hi", style="wild")


# ── what the model is asked ──────────────────────────────────────────────────


class _Completions:
    def __init__(self, error: Exception | None = None) -> None:
        self.kwargs: dict = {}
        self.error = error

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return iter(
            [
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="Hi"))], usage=None
                ),
                SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=11, completion_tokens=4, total_tokens=15),
                ),
            ]
        )


def ask(question, style, *, history=None, error=None):
    completions = _Completions(error)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    events = list(
        routes._stream_chat(
            question,
            tenant_id=None,
            request_id="req-1",
            user_id="user-1",
            settings=SETTINGS,
            llm_client=client,
            tracker=None,
            cache=None,
            use_cache=False,
            model="model-a",
            history=history,
            style=style,
        )
    )
    return completions.kwargs, events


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


def test_no_style_sends_no_parameters_and_no_instruction() -> None:
    sent, _ = ask("What is MLflow?", None)

    assert "temperature" not in sent and "max_tokens" not in sent and "top_p" not in sent
    assert sent["messages"] == [{"role": "user", "content": "What is MLflow?"}]


def test_precise_sends_its_parameters_and_its_instruction_before_the_conversation() -> None:
    history = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "reply"}]

    sent, _ = ask("Now?", PRESETS["precise"], history=history)

    assert (sent["temperature"], sent["max_tokens"]) == (0.3, 1024)
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"]
    assert "concisely" in sent["messages"][0]["content"]


def test_balanced_sends_parameters_but_no_system_message() -> None:
    sent, _ = ask("hi", PRESETS["balanced"])

    assert sent["temperature"] == 0.8
    assert [m["role"] for m in sent["messages"]] == ["user"]


def test_custom_sends_only_what_the_person_set() -> None:
    sent, _ = ask("hi", resolve_style("custom", CustomStyle(top_p=0.8), max_output_tokens=4096))

    assert sent["top_p"] == 0.8 and "temperature" not in sent and "max_tokens" not in sent


def test_the_done_event_says_how_many_tokens_were_sent_and_written_and_which_style() -> None:
    _, events = ask("hi", PRESETS["balanced"])

    done = next(e for e in events if e.event == "done").data
    assert (done["input_tokens"], done["output_tokens"], done["total_tokens"]) == (11, 4, 15)
    assert done["style"] == "balanced"


def test_a_provider_that_refuses_custom_settings_gets_a_plain_message_not_a_reference() -> None:
    refusal = type("Refusal", (Exception,), {"status_code": 400})(
        "temperature and top_p cannot both be set"
    )

    _, events = ask("hi", ReplyStyle("custom", temperature=0.5, top_p=0.5), error=refusal)

    message = next(e for e in events if e.event == "error").data["message"]
    assert "did not accept those settings" in message and "top_p" not in message


def test_a_failure_with_a_preset_is_still_a_reference_never_a_blame_on_the_settings() -> None:
    refusal = type("Refusal", (Exception,), {"status_code": 400})("bad")

    _, events = ask("hi", PRESETS["precise"], error=refusal)

    assert "Reference:" in next(e for e in events if e.event == "error").data["message"]


# ── the cache ────────────────────────────────────────────────────────────────


class _SpyCache:
    def __init__(self) -> None:
        self.lookups: list[tuple] = []
        self.stores: list[tuple] = []

    def lookup(self, request, *, semantic_query, semantic_scope):
        self.lookups.append((dict(request), semantic_scope))
        return None

    def store(self, request, entry, *, semantic_query, semantic_scope):
        self.stores.append((dict(request), semantic_scope))


def ask_with_cache(style):
    cache = _SpyCache()
    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    list(
        routes._stream_chat(
            "What is MLflow?",
            tenant_id=None,
            request_id="req-1",
            user_id="user-1",
            settings=SETTINGS,
            llm_client=client,
            tracker=None,
            cache=cache,
            use_cache=True,
            model="model-a",
            style=style,
        )
    )
    return cache


def test_a_cached_answer_is_keyed_by_the_style_so_another_style_never_gets_it() -> None:
    precise, balanced = ask_with_cache(PRESETS["precise"]), ask_with_cache(PRESETS["balanced"])

    assert precise.lookups[0][0]["style"] != balanced.lookups[0][0]["style"]
    assert (
        precise.lookups[0][1] != balanced.lookups[0][1]
    )  # the semantic cache is scoped by style too
    assert precise.stores and balanced.stores


def test_a_creative_or_custom_answer_is_neither_looked_up_nor_stored() -> None:
    for style in (PRESETS["creative"], ReplyStyle("custom", temperature=0.9)):
        cache = ask_with_cache(style)
        assert cache.lookups == [] and cache.stores == []


def test_with_no_style_the_key_is_the_organization_the_model_and_the_question() -> None:
    # A style adds nothing when there is none. What every key carries since an organization's answers became its own
    # (test_api.py: TestChatCache) is the organization; "-" is a request with none (local development).
    cache = ask_with_cache(None)

    assert cache.lookups[0][0] == {"tenant": "-", "model": "model-a", "question": "What is MLflow?"}
    assert cache.lookups[0][1] == "-|model-a"


# ── a model that takes only one of creativity and variety ────────────────────


class _Refuses400:
    """Refuses a request that carries both temperature and top_p, as some models do; takes anything else."""

    def __init__(self, always: bool = False) -> None:
        self.calls: list[dict] = []
        self.always = always

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.always or ("temperature" in kwargs and "top_p" in kwargs):
            raise type("Refusal", (Exception,), {"status_code": 400})(
                "temperature and top_p cannot both be set"
            )
        return _Completions().create(**kwargs)


def run_with(completions, style):
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return list(
        routes._stream_chat(
            "hi",
            tenant_id=None,
            request_id="req-1",
            user_id="user-1",
            settings=SETTINGS,
            llm_client=client,
            tracker=None,
            cache=None,
            use_cache=False,
            model="model-a",
            style=style,
        )
    )


def test_when_a_model_takes_only_one_it_is_asked_again_without_top_p_and_the_answer_says_so() -> (
    None
):
    completions = _Refuses400()
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9, max_tokens=500))

    assert len(completions.calls) == 2
    assert "top_p" not in completions.calls[1]
    assert (completions.calls[1]["temperature"], completions.calls[1]["max_tokens"]) == (0.4, 500)
    assert next(e for e in events if e.event == "done").data["ignored_settings"] == ["top_p"]
    assert not [e for e in events if e.event == "error"]


def test_nothing_is_retried_or_ignored_when_the_model_takes_the_settings() -> None:
    completions = _Completions()
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9))

    assert next(e for e in events if e.event == "done").data["ignored_settings"] == []


def test_a_refusal_without_both_settings_is_not_retried_and_is_told_plainly() -> None:
    completions = _Refuses400(always=True)
    events = run_with(completions, ReplyStyle("custom", temperature=0.4))

    assert len(completions.calls) == 1
    assert (
        "did not accept those settings"
        in next(e for e in events if e.event == "error").data["message"]
    )


def test_if_the_second_try_is_refused_too_the_person_is_told_not_looped() -> None:
    completions = _Refuses400(always=True)
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9))

    assert len(completions.calls) == 2  # once more, never again
    assert (
        "did not accept those settings"
        in next(e for e in events if e.event == "error").data["message"]
    )


def test_a_preset_is_never_retried() -> None:
    completions = _Refuses400(always=True)
    run_with(completions, PRESETS["precise"])

    assert len(completions.calls) == 1


# ── a refusal reported inside the stream, which carries a message and no status ──


def _stream_error(message: str):
    """What the OpenAI client raises when the gateway sends an error as a chunk of a streamed answer (HTTP 200): an APIError
    with the message and no status code, which is what a Custom style with both settings met on a provider that takes one."""
    import httpx
    import openai

    error = openai.APIError(message, httpx.Request("POST", "http://gateway/chat/completions"), body=None)
    assert not hasattr(error, "status_code")  # the reason the status check alone missed it
    return error


class _RefusesInStream:
    """Refuses, with a message and no status, a request that carries both temperature and top_p (or always)."""

    def __init__(self, message: str = "Cannot set both 'temperature' and 'top_p' parameters.", always: bool = False) -> None:
        self.calls: list[dict] = []
        self.message, self.always = message, always

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.always or ("temperature" in kwargs and "top_p" in kwargs):
            raise _stream_error(self.message)
        return _Completions().create(**kwargs)


def test_a_refusal_reported_inside_the_stream_is_asked_again_without_top_p() -> None:
    completions = _RefusesInStream()
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9, max_tokens=500))

    assert len(completions.calls) == 2
    assert "top_p" not in completions.calls[1]
    assert (completions.calls[1]["temperature"], completions.calls[1]["max_tokens"]) == (0.4, 500)
    assert next(e for e in events if e.event == "done").data["ignored_settings"] == ["top_p"]
    assert not [e for e in events if e.event == "error"]


@pytest.mark.parametrize(
    "message",
    [
        "Cannot set both 'temperature' and 'top_p' parameters.",
        "`temperature` and `top_p` cannot both be specified for this model.",
        "temperature and top p may not be used together",
    ],
)
def test_the_refusal_is_recognised_however_the_provider_words_it(message) -> None:
    completions = _RefusesInStream(message)
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9))

    assert len(completions.calls) == 2 and "top_p" not in completions.calls[1]
    assert not [e for e in events if e.event == "error"]


def test_if_that_refusal_comes_again_the_person_is_told_plainly_and_it_is_not_looped() -> None:
    completions = _RefusesInStream(always=True)
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9))

    assert len(completions.calls) == 2  # once more, never again
    message = next(e for e in events if e.event == "error").data["message"]
    assert "did not accept those settings" in message and "Reference:" not in message


def test_an_unrelated_error_without_a_status_is_not_taken_for_that_refusal() -> None:
    completions = _RefusesInStream("The upstream timed out.", always=True)
    events = run_with(completions, ReplyStyle("custom", temperature=0.4, top_p=0.9))

    assert len(completions.calls) == 1  # not retried
    message = next(e for e in events if e.event == "error").data["message"]
    assert "Reference:" in message and "did not accept" not in message


def test_a_refusal_that_mentions_both_is_not_retried_when_the_request_did_not_carry_both() -> None:
    completions = _RefusesInStream(always=True)
    run_with(completions, ReplyStyle("custom", temperature=0.4))  # no top p to take away

    assert len(completions.calls) == 1


def test_a_preset_is_never_retried_for_a_refusal_reported_inside_the_stream() -> None:
    completions = _RefusesInStream(always=True)
    run_with(completions, PRESETS["precise"])

    assert len(completions.calls) == 1


# ── providers that will not take stream_options, and the gateway's 422 ───────


class _StreamRefuses:
    """Like Anthropic behind the gateway: the call is accepted, and the first read of the stream fails if
    ``stream_options`` was sent ("Extra inputs are not permitted")."""

    def __init__(self, *, always_fail_read: bool = False) -> None:
        self.calls: list[dict] = []
        self.always_fail_read = always_fail_read

    def create(self, **kwargs):
        self.calls.append(kwargs)
        sent = "stream_options" in kwargs

        def chunks():
            if sent or self.always_fail_read:
                raise RuntimeError("400: stream_options: Extra inputs are not permitted")
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="Hi"))], usage=None
            )
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=" there"))], usage=None
            )
            yield SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10),
            )

        return chunks()


def settings_with(provider: str | None):
    endpoints = [SimpleNamespace(name="model-a", provider=provider)] if provider else []
    return SimpleNamespace(**{**SETTINGS.__dict__, "llm_gateway_endpoints": endpoints})


def run_settings(completions, settings, style=None):
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return list(
        routes._stream_chat(
            "hi",
            tenant_id=None,
            request_id="req-1",
            user_id="user-1",
            settings=settings,
            llm_client=client,
            tracker=None,
            cache=None,
            use_cache=False,
            model="model-a",
            style=style,
        )
    )


def test_an_anthropic_model_is_never_sent_stream_options_and_its_usage_still_counts() -> None:
    completions = _StreamRefuses()
    events = run_settings(completions, settings_with("anthropic"))

    assert len(completions.calls) == 1 and "stream_options" not in completions.calls[0]
    assert "".join(e.data["content"] for e in events if e.event == "token") == "Hi there"
    done = next(e for e in events if e.event == "done").data
    assert (done["input_tokens"], done["output_tokens"], done["total_tokens"]) == (7, 3, 10)
    assert not [e for e in events if e.event == "error"]


def test_an_openai_model_is_still_asked_for_its_token_count() -> None:
    completions = _Completions()
    run_settings(completions, settings_with("openai"))

    assert completions.kwargs["stream_options"] == {"include_usage": True}


def test_a_model_not_in_the_gateway_list_is_asked_and_asked_again_without_it_if_the_provider_refuses() -> (
    None
):
    completions = _StreamRefuses()
    events = run_settings(
        completions, settings_with(None)
    )  # made by hand in MLflow: provider unknown

    assert [("stream_options" in c) for c in completions.calls] == [True, False]
    assert (
        "".join(e.data["content"] for e in events if e.event == "token") == "Hi there"
    )  # nothing lost to the retry
    assert not [e for e in events if e.event == "error"]


def test_a_refusal_that_is_not_about_stream_options_is_not_retried_without_them() -> None:
    completions = _StreamRefuses(always_fail_read=True)
    events = run_settings(
        completions, settings_with("anthropic")
    )  # no stream_options sent, still refused

    assert len(completions.calls) == 1
    assert "Reference:" in next(e for e in events if e.event == "error").data["message"]


def test_the_gateways_422_for_temperature_with_top_p_is_handled_like_a_400() -> None:
    class Gateway422(_Refuses400):
        def create(self, **kwargs):
            self.calls.append(kwargs)
            if "temperature" in kwargs and "top_p" in kwargs:
                raise type("Unprocessable", (Exception,), {"status_code": 422})(
                    "Cannot set both 'temperature' and 'top_p' parameters."
                )
            return _Completions().create(**kwargs)

    completions = Gateway422()
    events = run_settings(
        completions, settings_with("anthropic"), ReplyStyle("custom", temperature=0.4, top_p=0.9)
    )

    assert len(completions.calls) == 2 and "top_p" not in completions.calls[1]
    assert next(e for e in events if e.event == "done").data["ignored_settings"] == ["top_p"]


def test_both_fallbacks_can_apply_to_one_request_and_each_is_tried_once() -> None:
    class Both:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            if "temperature" in kwargs and "top_p" in kwargs:
                raise type("Unprocessable", (Exception,), {"status_code": 422})(
                    "Cannot set both 'temperature' and 'top_p' parameters."
                )
            return _StreamRefuses().create(**kwargs)

    completions = Both()
    events = run_settings(
        completions, settings_with(None), ReplyStyle("custom", temperature=0.4, top_p=0.9)
    )

    assert len(completions.calls) == 3  # as asked, without top p, then without stream_options too
    assert "stream_options" not in completions.calls[2] and "top_p" not in completions.calls[2]
    assert not [e for e in events if e.event == "error"]


def test_an_empty_stream_is_an_empty_answer_not_a_crash() -> None:
    class Empty:
        def create(self, **kwargs):
            return iter([])

    events = run_settings(Empty(), settings_with("openai"))

    assert [e.event for e in events][-1] in ("done", "error")


def test_max_tokens_unsupported_swaps_to_max_completion_tokens() -> None:
    class MaxTokensRefused:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            if "max_tokens" in kwargs:
                def fail():
                    raise RuntimeError(
                        "400: Unsupported parameter: 'max_tokens' is not supported with this model. "
                        "Use 'max_completion_tokens' instead."
                    )
                    yield  # unreachable
                return fail()
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))], usage=None)])

    completions = MaxTokensRefused()
    events = run_settings(completions, settings_with("openai"), ReplyStyle("balanced", max_tokens=1000))

    assert len(completions.calls) == 2
    assert "max_tokens" in completions.calls[0]
    assert completions.calls[1].get("max_completion_tokens") == 1000
    assert not [e for e in events if e.event == "error"]


def test_temperature_deprecated_is_dropped_in_streaming() -> None:
    class TempRefused:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            if "temperature" in kwargs:
                def fail():
                    raise RuntimeError("400: `temperature` is deprecated for this model.")
                    yield  # unreachable
                return fail()
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))], usage=None)])

    completions = TempRefused()
    events = run_settings(completions, settings_with("openai"), ReplyStyle("balanced", temperature=0.7))

    assert len(completions.calls) == 2
    assert "temperature" in completions.calls[0]
    assert "temperature" not in completions.calls[1]
    assert not [e for e in events if e.event == "error"]


def test_temperature_unsupported_value_dropped_in_streaming() -> None:
    class TempUnsupportedValue:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            if "temperature" in kwargs:
                def fail():
                    raise RuntimeError(
                        "400: Unsupported value: 'temperature' does not support 1.4 with this model. "
                        "Only the default (1) value is supported."
                    )
                    yield  # unreachable
                return fail()
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))], usage=None)])

    completions = TempUnsupportedValue()
    events = run_settings(completions, settings_with("openai"), ReplyStyle("creative", temperature=1.4))

    assert len(completions.calls) == 2
    assert completions.calls[0].get("temperature") == 1.4
    assert "temperature" not in completions.calls[1]
    assert not [e for e in events if e.event == "error"]
