"""Limits on the conversation history sent with a chat, and the client-side trimming to fit them.

The API enforces these limits and the console uses ``trim_history`` so that a long conversation keeps
working: the oldest turns are dropped first.
"""

from __future__ import annotations

MAX_HISTORY_TURNS = 20
MAX_TURN_CHARS = 4000
MAX_HISTORY_CHARS = 24000


def trim_history(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """The most recent turns that fit the API's limits (oldest dropped first), as role/content dicts."""
    recent = [
        {"role": m["role"], "content": content[:MAX_TURN_CHARS]}
        for m in messages[-MAX_HISTORY_TURNS:]
        if isinstance(content := m.get("content"), str) and content
    ]
    while recent and sum(len(m["content"]) for m in recent) > MAX_HISTORY_CHARS:
        recent.pop(0)
    # A conversation sent to the model should start with a user turn.
    while recent and recent[0]["role"] != "user":
        recent.pop(0)
    return recent
