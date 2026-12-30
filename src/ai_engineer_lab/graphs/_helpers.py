"""Shared prompt-rendering, LLM call, and JSON-parsing helpers for graph nodes."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import ValidationError

from ai_engineer_lab.agents.manifest import pinned_template
from ai_engineer_lab.graphs.context import with_context
from ai_engineer_lab.prompts import registry
from ai_engineer_lab.prompts.template import PromptTemplate

_JSON_DECODER = json.JSONDecoder()


def summarize_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err["loc"]) or "(root)"
        parts.append(f"{field}: {err['msg']}")
    return "; ".join(parts)


def extract_json(text: str) -> dict[str, Any] | None:
    """Decode the first valid JSON object in ``text``, handling nested braces and trailing text."""
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = _JSON_DECODER.raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(obj, dict):
            return obj
        start = text.find("{", start + 1)
    return None


def feedback_block(last_raw: str | None, last_error: str | None) -> str:
    """Turn a prior validation failure into retry-prompt feedback text."""
    if not last_error:
        return ""
    return (
        f"\nYour previous response was: {last_raw!r}\n"
        f"It failed validation because: {last_error}\n"
        "Correct your response and try again, matching the required format exactly.\n"
    )


def chat_completion(
    messages: list[dict[str, Any]],
    *,
    client: Any,
    model: str,
    sampling_kwargs: Mapping[str, Any] | None = None,
    on_usage: Callable[[Any, str], None] | None = None,
) -> tuple[str, int]:
    """Call ``client.chat.completions.create`` safely, guarding empty ``choices``."""
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        **dict(sampling_kwargs or {}),
    )
    choices = getattr(response, "choices", None) or ()
    text = (choices[0].message.content or "") if choices else ""
    usage = getattr(response, "usage", None)
    if on_usage is not None:
        on_usage(usage, model)
    tokens = usage.total_tokens if usage else 0
    return text, tokens


def render_prompt(
    state: Mapping[str, Any], name: str, **variables: object
) -> tuple[str, dict[str, str]]:
    """Render prompt ``name`` behind conversation context and return updated prompt versions.

    Prefers an execution manifest's frozen template, then ``pinned_prompts`` (captured before a
    HITL pause), and finally the live prompt registry.
    """
    template = pinned_template(state, name)
    if template is None:
        pinned = state.get("pinned_prompts")
        frozen = pinned.get(name) if isinstance(pinned, Mapping) else None
        if isinstance(frozen, Mapping):
            template = PromptTemplate(
                name=name,
                version=str(frozen["version"]),
                description="",
                template=str(frozen["template"]),
            )
    if template is None:
        tenant = state.get("tenant_id")
        template = registry.get(name, tenant_id=tenant if isinstance(tenant, str) else None)
    existing_versions = state.get("prompt_versions")
    versions = {
        **(existing_versions if isinstance(existing_versions, Mapping) else {}),
        template.name: template.version,
    }
    return with_context(template.render({"user_input": state["user_input"], **variables}), state), versions
