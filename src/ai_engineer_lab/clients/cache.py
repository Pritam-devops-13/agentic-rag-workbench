"""Cache-friendly provider request construction and telemetry.

Provider prompt caching is not a response cache. The provider still runs the
model, but it can reuse work for a byte-identical prefix. Keep the system
prompt and retrieved RAG context first and stable; append conversation turns
and the newest user question afterwards.

The helpers target the prompt-cache fields supported by the installed OpenAI
client. Ollama-compatible endpoints may ignore or reject provider-specific
options, so only pass ``provider_cache_parameters`` to a supporting provider.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ai_engineer_lab.clients._common import canonical_json_sha256


@dataclass(frozen=True)
class PromptCachePlan:
    """One prompt with a stable reusable prefix and dynamic suffix."""

    model: str
    messages: list[dict[str, str]]
    prefix_fingerprint: str
    prompt_cache_key: str
    namespace: str = "rag"
    tenant_id: str | None = None

    @property
    def semantic_scope(self) -> str:
        """Scope semantic responses to the same tenant (when provided), namespace, model, and prefix."""
        parts = [self.namespace, self.model, self.prefix_fingerprint]
        if self.tenant_id:
            parts.insert(0, self.tenant_id)
        return ":".join(parts)


@dataclass(frozen=True)
class ProviderCacheUsage:
    """Provider-reported prompt-cache tokens for one model request."""

    input_tokens: int
    cached_tokens: int
    cache_write_tokens: int = 0

    @property
    def uncached_input_tokens(self) -> int:
        return max(0, self.input_tokens - self.cached_tokens)

    @property
    def cache_read_ratio(self) -> float:
        return self.cached_tokens / self.input_tokens if self.input_tokens else 0.0


def build_prompt_cache_plan(
    *,
    model: str,
    system_prompt: str,
    retrieved_context: str,
    user_prompt: str,
    conversation: Sequence[Mapping[str, str]] = (),
    namespace: str = "rag",
    tenant_id: str | None = None,
) -> PromptCachePlan:
    """Put stable system/RAG content before the changing conversation suffix."""
    normalized_model = model.strip()
    normalized_system = system_prompt.strip()
    normalized_user = user_prompt.strip()
    if not normalized_model:
        raise ValueError("model must not be empty")
    if not normalized_system:
        raise ValueError("system_prompt must not be empty")
    if not normalized_user:
        raise ValueError("user_prompt must not be empty")

    prefix = [{"role": "system", "content": normalized_system}]
    if retrieved_context.strip():
        prefix.append(
            {
                "role": "developer",
                "content": f"Retrieved context:\n{retrieved_context.strip()}",
            }
        )
    suffix = [
        {"role": str(message["role"]), "content": str(message["content"])}
        for message in conversation
    ]
    suffix.append({"role": "user", "content": normalized_user})

    fingerprint = canonical_json_sha256({"model": normalized_model, "messages": prefix})
    normalized_tenant = tenant_id.strip() if isinstance(tenant_id, str) and tenant_id.strip() else None
    key_prefix = f"{normalized_tenant}:{namespace}" if normalized_tenant else namespace
    return PromptCachePlan(
        model=normalized_model,
        messages=prefix + suffix,
        prefix_fingerprint=fingerprint,
        prompt_cache_key=f"{key_prefix}:{fingerprint[:32]}",
        namespace=namespace,
        tenant_id=normalized_tenant,
    )


def exact_request_payload(
    plan: PromptCachePlan,
    *,
    temperature: float = 0,
    extra_parameters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the complete deterministic payload used as the Redis exact key."""
    payload: dict[str, Any] = {
        "model": plan.model,
        "messages": plan.messages,
        "temperature": temperature,
    }
    if extra_parameters:
        payload.update(extra_parameters)
    return payload


def provider_cache_parameters(
    plan: PromptCachePlan,
    *,
    retention: Literal["in_memory", "24h"] = "in_memory",
) -> dict[str, str]:
    """Return kwargs accepted by OpenAI Chat Completions and Responses APIs."""
    return {
        "prompt_cache_key": plan.prompt_cache_key,
        "prompt_cache_retention": retention,
    }


def extract_provider_cache_usage(response: Any) -> ProviderCacheUsage:
    """Read cache telemetry from either Chat Completions or Responses output."""
    usage = _field(response, "usage", response)
    input_tokens = int(
        _field(usage, "input_tokens", _field(usage, "prompt_tokens", 0)) or 0
    )
    details = _field(
        usage,
        "input_tokens_details",
        _field(usage, "prompt_tokens_details", {}),
    )
    return ProviderCacheUsage(
        input_tokens=input_tokens,
        cached_tokens=int(_field(details, "cached_tokens", 0) or 0),
        cache_write_tokens=int(_field(details, "cache_write_tokens", 0) or 0),
    )


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)
