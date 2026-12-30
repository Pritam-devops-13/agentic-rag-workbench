"""Asking a model to answer in a reply style, and adapting to what the provider will take.

A reply style (``core/reply_style.py``) is a few parameters: creativity (temperature), variety of wording (top p) and a length cap
(max tokens). Providers differ in which of them they accept, so a request is made, and when the provider refuses a setting, it is
made again without it and the caller is told what was left out. Nothing here is specific to one screen: plain chat streams its
answer (``api/routes.py``), the Documents screen asks for the whole answer at once (``create_with_style``), and ``llm._guarded``
all share the single negotiation loop ``call_with_param_fallback``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, TypeVar

from ai_engineer_lab.core.reply_style import ReplyStyle

T = TypeVar("T")

DEFAULT_PARAM_RETRIES = 6

# Retained for callers importing the HTTP statuses associated with refused sampling parameters.
SETTINGS_REFUSED = (400, 422)


def error_text(exc: BaseException) -> str:
    """Lower-cased error message combined with any structured SDK response ``body``."""
    return f"{exc} {getattr(exc, 'body', '')}".lower()


def refused_temperature_with_top_p(exc: Exception, err_text: str) -> bool:
    """Did the model refuse temperature and top p together?

    Requires message evidence naming both parameters (from HTTP 400/422 or an in-stream refusal
    with no status code) so unrelated validation or context-length errors never trigger a wasted
    retry without ``top_p``. ``err_text`` is lower case.
    """
    _ = exc
    return "temperature" in err_text and ("top_p" in err_text or "top p" in err_text)


def is_unsupported_or_deprecated(err_text: str, param: str) -> bool:
    if param not in err_text:
        return False
    indicators = (
        "not support",
        "unsupported",
        "deprecated",
        "only the default",
        "not permitted",
        "not allowed",
    )
    return any(ind in err_text for ind in indicators)


def _record_ignored(ignored: list[str], param: str) -> None:
    if param not in ignored:
        ignored.append(param)


def _adapt_kwargs(
    params: dict[str, Any],
    exc: Exception,
    ignored: list[str],
    *,
    allow_drop_top_p_on_conflict: bool,
    drop_stream_options: bool,
    on_max_tokens_dropped: Callable[[dict[str, Any]], None] | None,
) -> bool:
    """Mutate ``params`` in place to drop/rewrite refused provider settings. Returns True if changed."""
    err_text = error_text(exc)
    changed = False
    if drop_stream_options and "stream_options" in params and "stream_options" in err_text:
        params.pop("stream_options")
        return True
    if "max_tokens" in params and "max_completion_tokens" in err_text:
        params["max_completion_tokens"] = params.pop("max_tokens")
        changed = True
    elif "max_tokens" in params and is_unsupported_or_deprecated(err_text, "max_tokens"):
        params.pop("max_tokens")
        _record_ignored(ignored, "max_tokens")
        changed = True
        if on_max_tokens_dropped is not None:
            on_max_tokens_dropped(params)
    if (
        allow_drop_top_p_on_conflict
        and "temperature" in params
        and "top_p" in params
        and refused_temperature_with_top_p(exc, err_text)
    ):
        params.pop("top_p")
        _record_ignored(ignored, "top_p")
        changed = True
    for param in ("temperature", "top_p"):
        if param in params and is_unsupported_or_deprecated(err_text, param):
            params.pop(param)
            _record_ignored(ignored, param)
            changed = True
    return changed


def call_with_param_fallback(
    invoke: Callable[[dict[str, Any]], T],
    kwargs: dict[str, Any],
    *,
    max_retries: int = DEFAULT_PARAM_RETRIES,
    allow_drop_top_p_on_conflict: bool = True,
    drop_stream_options: bool = False,
    is_negotiable_error: Callable[[Exception], bool] | None = None,
    on_max_tokens_dropped: Callable[[dict[str, Any]], None] | None = None,
    ignored: list[str] | None = None,
    retry_if_captured: Callable[[], bool] | None = None,
) -> tuple[T, dict[str, Any], list[str]]:
    """Invoke ``invoke(params)``, retrying with refused parameters adapted or dropped.

    Returns ``(result, effective_params, ignored_params)``.
    """
    params = dict(kwargs)
    dropped = ignored if ignored is not None else []
    for _ in range(max_retries):
        try:
            return invoke(params), params, dropped
        except Exception as exc:
            if retry_if_captured is not None and not retry_if_captured():
                raise
            if is_negotiable_error is not None and not is_negotiable_error(exc):
                raise
            if not _adapt_kwargs(
                params,
                exc,
                dropped,
                allow_drop_top_p_on_conflict=allow_drop_top_p_on_conflict,
                drop_stream_options=drop_stream_options,
                on_max_tokens_dropped=on_max_tokens_dropped,
            ):
                raise
    raise RuntimeError("the model refused the request after retrying parameters")


@dataclass
class ParamFallbackState:
    """Shared negotiation state between ``create_with_style``/``open_stream`` and ``llm._guarded``."""

    allow_drop_top_p_on_conflict: bool = True
    drop_stream_options: bool = False
    active: bool = False
    ignored: list[str] = field(default_factory=list)
    effective_kwargs: dict[str, Any] | None = None


_capture: ContextVar[ParamFallbackState | None] = ContextVar("llm_param_fallback", default=None)


def current_param_fallback() -> ParamFallbackState | None:
    """Return the active negotiation capture state set by a style or stream caller, if any."""
    return _capture.get()


@contextmanager
def capture_param_fallbacks(
    *,
    allow_drop_top_p_on_conflict: bool = True,
    drop_stream_options: bool = False,
) -> Iterator[ParamFallbackState]:
    """Let ``llm._guarded`` own parameter negotiation once and report dropped settings back."""
    state = ParamFallbackState(
        allow_drop_top_p_on_conflict=allow_drop_top_p_on_conflict,
        drop_stream_options=drop_stream_options,
    )
    token = _capture.set(state)
    try:
        yield state
    finally:
        _capture.reset(token)


def style_kwargs(style: ReplyStyle | None, min_output_tokens: int | None = None) -> dict[str, Any]:
    """What a reply style asks of the model, with the model's least output length applied to a preset's cap.

    ``LLM_MIN_OUTPUT_TOKENS`` raises a cap, never lowers it, and leaves Custom alone: a length a person chose is theirs.
    """
    kwargs = style.kwargs() if style else {}
    if (
        min_output_tokens
        and style is not None
        and style.name != "custom"
        and kwargs.get("max_tokens", min_output_tokens) < min_output_tokens
    ):
        kwargs["max_tokens"] = min_output_tokens
    return kwargs


def incomplete_reason(
    answer: str, finish_reason: str | None, output_cap: int | None, written: int | None
) -> str | None:
    """Why an answer is not whole, or None when it is.

    ``"empty"``: no visible text came back (a model that thinks first can spend its whole cap before it writes).
    ``"length"``: it stopped at the length cap, mid-sentence. The provider's own finish reason decides when it gave one;
    without one, an answer that used the whole cap is taken to have been cut off.
    """
    if not answer.strip():
        return "empty"
    if finish_reason == "length":
        return "length"
    if finish_reason is None and output_cap and written is not None and written >= output_cap:
        return "length"
    return None


def create_with_style(
    llm_client: Any,
    *,
    model: str,
    messages: list[dict[str, str]],
    style: ReplyStyle | None,
    min_output_tokens: int | None = None,
    unstyled: dict[str, Any] | None = None,
) -> tuple[Any, list[str], int | None]:
    """Ask for the whole answer at once, adapting to what the provider will take.

    Returns the provider's response, what had to be left out (``"top_p"``, ``"temperature"``, ``"max_tokens"``) and the length
    cap that was in force at the end (None when there was none, or the model would not take one). With no ``style`` the call
    carries ``unstyled`` (the caller's own fixed settings) and nothing else.
    """
    kwargs = style_kwargs(style, min_output_tokens) if style is not None else dict(unstyled or {})
    request_kwargs = {"model": model, "messages": messages, **kwargs}
    allow_pair_drop = style is not None and style.name == "custom"
    with capture_param_fallbacks(allow_drop_top_p_on_conflict=allow_pair_drop) as state:
        response, effective, ignored = call_with_param_fallback(
            lambda params: llm_client.chat.completions.create(**params),
            request_kwargs,
            max_retries=5,
            allow_drop_top_p_on_conflict=allow_pair_drop,
            retry_if_captured=lambda: not state.active,
        )
    if state.active:
        effective = state.effective_kwargs or effective
        ignored = list(state.ignored)
    cap = effective.get("max_tokens") or effective.get("max_completion_tokens")
    return response, ignored, cap
