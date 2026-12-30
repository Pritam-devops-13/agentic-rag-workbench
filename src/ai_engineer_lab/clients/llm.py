"""OpenAI-compatible client for the MLflow AI Gateway."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx
from openai import APIStatusError, APITimeoutError, OpenAI

from ai_engineer_lab.clients._common import gateway_endpoints_of, is_real_number
from ai_engineer_lab.clients.provider_health import (
    CountingClient,
    breaker,
    run_guarded_call,
)
from ai_engineer_lab.clients.provider_limits import check_provider_limits
from ai_engineer_lab.clients.style_call import (
    DEFAULT_PARAM_RETRIES,
    SETTINGS_REFUSED,
    call_with_param_fallback,
    current_param_fallback,
)
from ai_engineer_lab.core import token_allowance
from ai_engineer_lab.core.config import GatewayEndpoint, Settings, get_settings

# What the OpenAI client waits for one attempt when nothing says otherwise (its own default read timeout).
_DEFAULT_ATTEMPT_SECONDS = 600.0
MAX_PARAM_RETRIES = DEFAULT_PARAM_RETRIES

_model_override: ContextVar[str | None] = ContextVar("llm_model_override", default=None)
# The models this request's organization may use, or None for no restriction (a background job, a local run). Set once per
# request by the model routes' settings dependency (api/limits_enforcement.py); every model call is checked against it.
_allowed_models: ContextVar[frozenset[str] | None] = ContextVar("llm_allowed_models", default=None)


class ModelNotAllowed(ValueError):
    """A model call for a model the organization has not been given. Never says which models it has."""


def restrict_models(models: frozenset[str] | None) -> None:
    """Allow only ``models`` for the rest of this request (None: all). Called from the request's own task."""
    _allowed_models.set(models)


@contextmanager
def scoped_allowed_models(models: frozenset[str] | None) -> Iterator[None]:
    """Allow only ``models`` inside this block and always restore the previous restriction."""
    token = _allowed_models.set(models)
    try:
        yield
    finally:
        _allowed_models.reset(token)


def is_model_allowed(model: str | None) -> bool:
    """Whether this request's organization may use ``model`` (``check_model_allowed`` without the exception)."""
    allowed = _allowed_models.get()
    return allowed is None or model in allowed


def check_model_allowed(model: str | None) -> None:
    allowed = _allowed_models.get()
    if allowed is not None and model not in allowed:
        raise ModelNotAllowed("This model is not available to your organization.")


# Providers whose gateway adapter forwards ``stream_options`` to an API that rejects it ("Extra inputs are not permitted"):
# the token count of a streamed answer then comes from the gateway's own usage, or an estimate.
_NO_STREAM_OPTIONS = frozenset({"anthropic"})


def takes_stream_options(settings: Any, model: str) -> bool:
    """Whether to ask this model's stream for its token count. A model that is not in the gateway list (made by hand in
    MLflow) is asked, and the request is made again without it if the provider refuses."""
    providers = {e.name: e.provider for e in gateway_endpoints_of(settings)}
    return providers.get(model) not in _NO_STREAM_OPTIONS


def model_ids(settings: Any) -> dict[str, str]:
    """What each configured model is called by its provider (``Haiku_model`` -> ``claude-haiku-5-5``), for every screen that names
    a model: the name this app uses for it is an endpoint, not something a person recognises. A model made by hand in MLflow
    has none. Every configured model is here, not only the ones an organization may use now, so its history stays readable."""
    return {e.name: e.model for e in gateway_endpoints_of(settings)}


@dataclass(frozen=True)
class Sampling:
    """How a registry agent wants its model sampled; a field left None is not sent."""

    max_tokens: int | None = None
    top_p: float | None = None
    temperature: float | None = None

    def is_empty(self) -> bool:
        return self.max_tokens is None and self.top_p is None and self.temperature is None


_sampling_override: ContextVar[Sampling | None] = ContextVar("llm_sampling_override", default=None)


def known_model_names(settings: Any) -> frozenset[str]:
    """Return the bounded set of model names Prometheus labels may use."""
    gateway_endpoints = gateway_endpoints_of(settings)
    return frozenset(
        {
            *(getattr(settings, "llm_endpoints", None) or ()),
            *(e.name for e in gateway_endpoints),
            *filter(None, [getattr(settings, "llm_model", None)]),
        }
    )


def get_llm_client(settings: Settings | None = None) -> OpenAI:
    """Return a client pointed at MLflow's OpenAI-compatible gateway API."""
    resolved = settings or get_settings()
    headers = (
        {"X-MLFLOW-WORKSPACE": resolved.llm_gateway_workspace}
        if resolved.llm_gateway_workspace
        else None
    )
    # How long one call may go without an answer (``LLM_TIMEOUT_SECONDS``), and how many times a failed attempt is tried again
    # (``LLM_MAX_RETRIES``): the worst a call that never answers costs is (retries + 1) of these. Without a value the client's own
    # defaults apply (600 s and two retries, 30 minutes in all).
    seconds = getattr(resolved, "llm_timeout_seconds", None)
    retries = getattr(resolved, "llm_max_retries", None)
    failures = getattr(resolved, "llm_breaker_failures", None)
    open_seconds = getattr(resolved, "llm_breaker_open_seconds", None)
    if failures is not None and open_seconds:
        breaker.configure(failures, open_seconds)
    gateway_endpoints = gateway_endpoints_of(resolved)
    known = known_model_names(resolved)
    client_kwargs: dict[str, Any] = {
        "base_url": resolved.llm_base_url,
        "api_key": resolved.llm_api_key,
        "default_headers": headers,
        "http_client": CountingClient(),
    }
    if seconds:
        client_kwargs["timeout"] = httpx.Timeout(seconds, connect=5.0)
    if retries is not None:
        client_kwargs["max_retries"] = retries
    return _guarded(
        OpenAI(**client_kwargs),
        # The models that have provider figures; every other model is called without a check.
        {e.name: e for e in gateway_endpoints if e.has_limits},
        known or None,
    )


def _attempt_seconds(client: OpenAI, requested: Any = None) -> float:
    """How long one attempt of a call waits for the model: the call's own ``timeout`` when it gave one, else the client's."""
    for value in (requested, getattr(client, "timeout", None)):
        if isinstance(value, httpx.Timeout):
            value = value.read
        if is_real_number(value) and value > 0:
            return float(value)
    return _DEFAULT_ATTEMPT_SECONDS


def _is_negotiable_status_error(exc: Exception) -> bool:
    return isinstance(exc, APIStatusError) or getattr(exc, "status_code", None) in SETTINGS_REFUSED


def _guarded(
    client: OpenAI,
    limited: Mapping[str, GatewayEndpoint] | None = None,
    known: frozenset[str] | None = None,
) -> OpenAI:
    """Guard every chat completion through ``run_guarded_call`` and ``call_with_param_fallback``."""
    completions = client.chat.completions
    create = completions.create
    limited = limited or {}

    def guarded_create(*args: Any, **kwargs: Any) -> Any:
        model = kwargs.get("model")
        name = model if isinstance(model, str) else "unknown"
        label = name if known is None or name in known else "other"
        attempt = _attempt_seconds(client, kwargs.get("timeout"))
        capture = current_param_fallback()

        def invoke(clamped_seconds: float | None) -> Any:
            call_kwargs = dict(kwargs)
            if clamped_seconds is not None:
                call_kwargs["timeout"] = httpx.Timeout(
                    clamped_seconds, connect=min(5.0, clamped_seconds)
                )
            if capture is not None:
                capture.active = True
                capture.effective_kwargs = call_kwargs
            result, effective, _ = call_with_param_fallback(
                lambda params: create(*args, **params),
                call_kwargs,
                max_retries=MAX_PARAM_RETRIES,
                allow_drop_top_p_on_conflict=(
                    capture.allow_drop_top_p_on_conflict if capture is not None else True
                ),
                drop_stream_options=capture.drop_stream_options if capture is not None else False,
                is_negotiable_error=_is_negotiable_status_error,
                on_max_tokens_dropped=lambda params: token_allowance.check_call(
                    params.get("messages"), None
                ),
                ignored=capture.ignored if capture is not None else None,
            )
            if capture is not None:
                capture.effective_kwargs = effective
            return result

        return run_guarded_call(
            model=name,
            label=label,
            breaker_instance=breaker,
            check_allowed=check_model_allowed,
            check_limits=lambda: check_provider_limits(
                limited.get(model) if isinstance(model, str) else None
            ),
            check_token_allowance=True,
            messages=kwargs.get("messages"),
            max_output_tokens=kwargs.get("max_tokens") or kwargs.get("max_completion_tokens"),
            attempt_seconds=attempt,
            timeout_error_types=(APITimeoutError,),
            invoke=invoke,
            on_result=lambda result: token_allowance.spend(token_allowance.tokens_used(result)),
        )

    completions.create = guarded_create  # type: ignore[method-assign]
    return client


def get_llm_model(settings: Settings | None = None) -> str:
    """Resolve the request-scoped endpoint, falling back to the configured default."""
    return _model_override.get() or (settings or get_settings()).llm_model


def resolve_llm_model(requested: str | None, settings: Settings) -> str:
    """Resolve and validate a client-selected gateway endpoint."""
    if requested is None:
        return settings.llm_model
    endpoint = requested
    if settings.llm_endpoints and endpoint not in settings.llm_endpoints:
        allowed = ", ".join(settings.llm_endpoints)
        raise ValueError(f"unknown model endpoint {endpoint!r}; allowed endpoints: {allowed}")
    return endpoint


@contextmanager
def use_llm_model(model: str) -> Iterator[None]:
    """Select a gateway endpoint for nested agent calls in this execution context."""
    token = _model_override.set(model)
    try:
        yield
    finally:
        _model_override.reset(token)


@contextmanager
def use_llm_sampling(
    *, max_tokens: int | None = None, top_p: float | None = None, temperature: float | None = None
) -> Iterator[None]:
    """Sample the model calls made inside this block the way an agent's spec says. All None changes nothing."""
    sampling = Sampling(max_tokens=max_tokens, top_p=top_p, temperature=temperature)
    if sampling.is_empty():
        yield
        return
    token = _sampling_override.set(sampling)
    try:
        yield
    finally:
        _sampling_override.reset(token)


def llm_sampling_kwargs(default_temperature: float = 0) -> dict[str, Any]:
    """Keyword arguments for ``chat.completions.create``: the temperature (the agent's, else ``default_temperature``)
    and, only when the agent set them, ``max_tokens`` and ``top_p``."""
    sampling = _sampling_override.get()
    if sampling is None:
        return {"temperature": default_temperature}
    kwargs: dict[str, Any] = {
        "temperature": default_temperature if sampling.temperature is None else sampling.temperature
    }
    if sampling.max_tokens is not None:
        kwargs["max_tokens"] = sampling.max_tokens
    if sampling.top_p is not None:
        kwargs["top_p"] = sampling.top_p
    return kwargs
