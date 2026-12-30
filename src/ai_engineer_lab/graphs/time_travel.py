"""Time travel, durable replay, and idempotent side effects.

A checkpointed graph survives process restarts because LangGraph's
``PostgresSaver`` writes one checkpoint per superstep. This module adds two
capabilities that durability alone does not provide:

1. Time travel — ``list_checkpoints`` walks a thread's full checkpoint
   history (``graph.get_state_history``), and ``rewind`` forks execution from
   any earlier checkpoint and replays forward from there
   (``graph.update_state`` + ``graph.invoke(None, ...)``), optionally with
   different state than what actually happened — e.g. "what if the human had
   approved instead of rejected?" without touching the original history,
   which LangGraph keeps immutable (a fork always writes a NEW checkpoint).

2. Idempotent side effects — replaying a thread (via ``rewind``, or via a
   crash-and-resume) can run an already-executed node a second time. For a
   pure function that is harmless; for a node with a real side effect (send
   an email, charge a card, call ``ActionExecutor.execute``) it is not.
   ``run_once`` guards exactly that: it keys a side effect's result by
   (thread_id, an idempotency key) in a LangGraph ``BaseStore`` and returns
   the persisted result on any later call instead of re-running ``fn``.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from langgraph.store.base import BaseStore

IDEMPOTENCY_NAMESPACE_ROOT = "idempotency"


def idempotency_key(*parts: str) -> str:
    """Build a short, stable key from arbitrary text parts.

    Hashed (rather than joined raw) so a part containing the separator, or an
    overly long proposed action, can never collide with or break another key.
    """
    joined = "\x1f".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def run_once(
    store: BaseStore,
    thread_id: str,
    key: str,
    fn: Callable[[], str],
    *,
    should_cache: Callable[[str], bool] | None = None,
) -> tuple[str, bool]:
    """Run ``fn()`` at most once per (thread_id, key); return (result, replayed).

    The first call executes ``fn`` and persists its result (unless ``should_cache``
    returns False, so transient errors can be retried on rewind). Every later call
    with the same thread_id/key — for example after ``rewind`` forks back to
    a checkpoint before this action and replays forward again — returns the
    persisted result without calling ``fn`` again. ``replayed`` tells the
    caller which of those two happened, mainly so tests can assert on it.

    Note: for non-idempotent external side effects there is still the standard
    at-least-once crash window between ``fn()`` completing and ``store.put(...)``.
    """
    namespace = (IDEMPOTENCY_NAMESPACE_ROOT, thread_id)
    existing = store.get(namespace, key)
    if existing is not None:
        return existing.value["result"], True

    result = fn()
    if should_cache is None or should_cache(result):
        store.put(namespace, key, {"result": result})
    return result, False


def list_checkpoints(graph: Any, thread_id: str) -> list[dict[str, Any]]:
    """Return a thread's checkpoint history, most recent first.

    Each entry is a durable point the thread has actually passed through:
    its checkpoint_id (pass this to ``rewind`` to resume from exactly here),
    which superstep produced it, which node(s) run next, and the full state
    snapshot at that point.
    """
    config = {"configurable": {"thread_id": thread_id}}
    return [
        {
            "checkpoint_id": snapshot.config["configurable"]["checkpoint_id"],
            # The checkpoint this one followed. A rewind makes a second checkpoint with the same parent: that is how
            # the branches of a thread tell themselves apart.
            "parent_checkpoint_id": (
                snapshot.parent_config["configurable"].get("checkpoint_id") if snapshot.parent_config else None
            ),
            "step": snapshot.metadata.get("step"),
            "next": snapshot.next,
            "values": snapshot.values,
        }
        for snapshot in graph.get_state_history(config)
    ]


def rewind(
    graph: Any,
    thread_id: str,
    checkpoint_id: str,
    *,
    update: dict[str, Any] | None = None,
    as_node: str | None = None,
) -> dict[str, Any]:
    """Fork a thread from an earlier checkpoint and replay forward from there.

    With no ``update``, this is a literal replay: execution resumes exactly
    as it originally did from that checkpoint. Passing ``update`` (with
    ``as_node`` naming which node's output it stands in for) changes history
    at the fork point — e.g. resuming as though a human had approved instead
    of rejected — without mutating the original checkpoint chain, since
    ``update_state`` always writes a new checkpoint rather than editing one.
    """
    # checkpoint_ns must be present (even empty) for the checkpointer to accept
    # this as a valid checkpoint pointer, not just a thread pointer — omitting
    # it raises KeyError deep inside update_state/put. "" is the root
    # namespace, which is all this project's non-subgraph graphs ever use.
    base_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": checkpoint_id}}
    fork_config = (
        graph.update_state(base_config, update, as_node=as_node) if update is not None else base_config
    )
    return graph.invoke(None, config=fork_config)
