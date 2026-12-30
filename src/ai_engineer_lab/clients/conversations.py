"""Client for the saved-conversation and chat endpoints.

Over an ``httpx.AsyncClient`` the caller owns (it carries the session). Every refusal is an
``httpx.HTTPStatusError`` for the caller to show; nothing here reads the database.
"""

from __future__ import annotations

from typing import Any

from ai_engineer_lab.clients._common import parse_iso_datetime
from ai_engineer_lab.clients.http_errors import BaseApiClient

TITLE_FALLBACK = "New conversation"


class ConversationsApi(BaseApiClient):
    async def list(self, limit: int = 50) -> list[dict[str, Any]]:
        response = await self._client.get(self._url("conversations"), params={"limit": limit})
        response.raise_for_status()
        return list(response.json())

    async def get(
        self, conversation_id: str, *, limit: int = 100, before_seq: int | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        response = await self._client.get(self._url("conversations", conversation_id), params=params)
        response.raise_for_status()
        return dict(response.json())

    async def rename(self, conversation_id: str, title: str) -> dict[str, Any]:
        response = await self._client.patch(
            self._url("conversations", conversation_id), json={"title": title}
        )
        response.raise_for_status()
        return dict(response.json())

    async def delete(self, conversation_id: str) -> None:
        response = await self._client.delete(self._url("conversations", conversation_id))
        response.raise_for_status()

    async def erase_mine(self) -> int:
        response = await self._client.delete(self._url("conversations"))
        response.raise_for_status()
        return int(response.json()["deleted"])


def label(conversation: dict[str, Any]) -> str:
    """One line for a picker: the title, how many messages, and when it was last active."""
    title = conversation.get("title") or TITLE_FALLBACK
    count = int(conversation.get("message_count") or 0)
    when = _when(conversation.get("updated_at"))
    return f"{title} · {count} message{'s' if count != 1 else ''}" + (f" · {when}" if when else "")


def _when(value: Any) -> str:
    parsed = parse_iso_datetime(value)
    return parsed.strftime("%d %b %H:%M") if parsed is not None else ""


def messages_for_display(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """The conversation's messages as the console keeps them: role and text, plus what describes the answer."""
    return [
        {
            "role": m["role"],
            "content": m["content"],
            "source": m.get("source") or "chat",
            "metadata": {
                **(m.get("metadata") or {}),
                **({"agent": m["agent"]} if m.get("agent") else {}),
            },
        }
        for m in detail.get("messages", [])
    ]


def answer_caption(metadata: dict[str, Any]) -> str:
    """The small line under a stored answer: model, tokens, whether it came from the cache, and its trace."""
    parts = []
    if metadata.get("agent"):
        parts.append(f"agent {metadata['agent']}")
    if metadata.get("model"):
        parts.append(str(metadata["model"]))
    if metadata.get("input_tokens") is not None and metadata.get("output_tokens") is not None:
        parts.append(f"{metadata['input_tokens']} in / {metadata['output_tokens']} out tokens")
    elif metadata.get("total_tokens") is not None:
        parts.append(f"{metadata['total_tokens']} tokens")
    if isinstance(metadata.get("cost_usd"), int | float):
        parts.append(f"${metadata['cost_usd']:.4f}")
    if metadata.get("cached"):
        parts.append("from the cache")
    if metadata.get("trace_id"):
        parts.append(f"trace `{metadata['trace_id']}`")
    if metadata.get("truncated"):
        parts.append("shortened when stored")
    return " · ".join(parts)
