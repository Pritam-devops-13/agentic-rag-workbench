"""Saving a conversation while /chat answers it (docs/chat_history.md).

One ``ChatHistorySession`` per request. ``prepare()`` runs before the model is asked: it checks that the caller may
use the conversation (the authorization seam decides, not the store), loads what the model should remember, and
refuses a full conversation before any tokens are spent. ``save()`` runs after the answer has been streamed: a
storage failure is reported (``history_saved: false``) and never withholds the answer the user already has.

Connections are opened for the moment they are needed, not held while the answer streams.
"""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg

from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.sync import can_sync
from ai_engineer_lab.clients.chat_history import trim_history
from ai_engineer_lab.clients.conversation_title import generate_title
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.chat_store import (
    DOCUMENTS,
    ChatStore,
    ConversationFull,
    postgres_chat_store,
    title_from,
)

logger = logging.getLogger(__name__)

# Titles are written off the request thread: the answer has already been streamed, and a slow model must never hold up
# the next request. A small pool is enough (one short call per new conversation); the work is best effort.
_title_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="chat-title")

# How many of a documents conversation's latest turns are read before a follow-up (thread_focus keeps the ones it needs).
EARLIER_TURNS = 3

NOT_FOUND = "That conversation was not found."
UNAVAILABLE = "Saved conversations are temporarily unavailable. Try again shortly."


class ChatHistoryRefused(Exception):
    """The conversation cannot be used for this request; ``message`` is safe to show the user.

    ``status_code`` is the HTTP status for routes that answer with one (``/chat`` streams, so it reports the
    message as an ``error`` event instead).
    """

    def __init__(self, message: str, status_code: int = 404) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def write_title(
    settings: Settings,
    tenant_id: str,
    conversation_id: str,
    replacing: str,
    question: str,
    answer: str,
) -> bool:
    """Ask the model for a title and store it if the conversation still has its first title. Never raises."""
    try:
        title = generate_title(question, answer, settings)
        if title and settings.chat_history_redact_stored:
            from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info

            title = redact_sensitive_info(title).redacted_text
        if not title:
            return False
        with postgres_chat_store(tenant_id, settings) as store:
            return store.set_generated_title(conversation_id, title, replacing=replacing)
    except Exception:
        logger.exception("chat history: could not title conversation %s", conversation_id)
        return False


def schedule_title(
    settings: Settings,
    tenant_id: str,
    conversation_id: str,
    replacing: str,
    question: str,
    answer: str,
) -> None:
    """Title a new conversation in the background."""
    _title_pool.submit(
        write_title, settings, tenant_id, conversation_id, replacing, question, answer
    )


class ChatHistorySession:
    def __init__(
        self,
        settings: Settings,
        user: AuthenticatedUser,
        *,
        conversation_id: str | None,
        documents: bool = False,
    ) -> None:
        self.settings = settings
        self.user = user
        # True for a session of the Documents screen. Conversations about documents and conversations of chat or agent runs
        # are kept apart: a session reaches only its own kind, and the other kind answers as if it did not exist.
        self.documents = documents
        self.conversation_id = conversation_id  # None: create one when the first answer is saved
        # The id a new conversation will get, chosen now so the first answer's MLflow trace can already carry it and the
        # conversation is one session from its first turn.
        self.planned_id = None if conversation_id else uuid.uuid4().hex
        # A documents conversation's latest saved messages (oldest first), read by ``prepare``: what the question that follows is
        # understood against (api/document_routes.py, rag/thread_focus.py). Empty for a new conversation and for chat and agents.
        self.earlier: list[Any] = []

    @property
    def key(self) -> str | None:
        """The conversation's id, or the one it is about to get: what ties its traces together in MLflow."""
        return self.conversation_id or self.planned_id

    # ── before the model is asked ────────────────────────────────────────────

    def prepare(self) -> list[dict[str, str]]:
        """What the model should remember (oldest first, within the same limits the client observes)."""
        try:
            with postgres_chat_store(self.user.tenant_id, self.settings) as store:
                if self.conversation_id is None:
                    if not can_sync(self.user, Action.CONVERSATION_CREATE):
                        raise ChatHistoryRefused("You may not save conversations.", 403)
                    return []
                conversation = self._owned(store, self.conversation_id)
                if conversation.message_count + 2 > self.settings.chat_history_max_messages:
                    raise ChatHistoryRefused(
                        f"This conversation has reached its limit of {self.settings.chat_history_max_messages} "
                        "messages. Start a new one.",
                        409,
                    )
                if self.documents:
                    # The saved turns are not fed to the model as memory (docs/chat_history.md). They are read so that a follow-up
                    # can be understood and searched where the conversation has been looking (rag/thread_focus.py).
                    self.earlier = store.messages(self.conversation_id, limit=2 * EARLIER_TURNS)
                    return []
                return trim_history(store.recent_turns(self.conversation_id, 40))
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            logger.warning("chat history unavailable before answering: %s", type(exc).__name__)
            raise ChatHistoryRefused(UNAVAILABLE, 503) from exc

    def _owned(self, store: ChatStore, conversation_id: str) -> Any:
        try:
            conversation = store.get_conversation(conversation_id)
        except KeyError:
            raise ChatHistoryRefused(NOT_FOUND) from None
        # A conversation of the other kind is concealed exactly like a missing one. One with no turn yet has no kind and
        # belongs to whoever uses it first.
        if conversation.origin is not None and (conversation.origin == DOCUMENTS) != self.documents:
            raise ChatHistoryRefused(NOT_FOUND)
        resource = Resource(
            ResourceType.CONVERSATION,
            conversation.id,
            self.user.tenant_id,
            conversation.owner_id,
            shared=conversation.shared,
        )
        if not can_sync(self.user, Action.CONVERSATION_WRITE, resource):
            # Concealed: another user's conversation answers exactly like one that does not exist.
            raise ChatHistoryRefused(NOT_FOUND)
        return conversation

    # ── after the answer ─────────────────────────────────────────────────────

    def save(
        self,
        question: str,
        answer: str,
        *,
        source: str = "chat",
        question_metadata: dict[str, Any] | None = None,
        answer_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store the turn, tagged with the API it came through (``chat``, ``agent`` or ``documents``). Always returns what the
        response should say; never raises."""
        if self.settings.chat_history_redact_stored:
            from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info

            question = redact_sensitive_info(question).redacted_text
            answer = redact_sensitive_info(answer).redacted_text
        first_title: str | None = None
        try:
            with postgres_chat_store(self.user.tenant_id, self.settings) as store:
                if self.conversation_id is None:
                    self._expire_old(store)
                    first_title = title_from(question)
                    created = store.create_conversation(
                        self.user.user_id,
                        first_title,
                        conversation_id=self.planned_id,
                        **({"origin": DOCUMENTS} if self.documents else {}),
                    )
                    self.conversation_id = created.id
                _, answer_seq = store.append_turn(
                    self.conversation_id,
                    user_text=question,
                    assistant_text=answer,
                    user_metadata=question_metadata,
                    assistant_metadata=answer_metadata,
                    source=source,
                    user_id=self.user.user_id,
                    user_email=self.user.email,
                    user_role=self.user.role,
                )
            saved: dict[str, Any] = {
                "history_saved": True,
                "conversation_id": self.conversation_id,
                "message_seq": answer_seq,
            }
            # Only a conversation created by this very turn is titled: an existing one keeps its title (or its rename).
            if first_title and self.settings.chat_title_generation:
                try:
                    schedule_title(
                        self.settings,
                        self.user.tenant_id,
                        self.conversation_id,
                        first_title,
                        question,
                        answer,
                    )
                    saved["title_pending"] = True
                except Exception:
                    logger.exception("chat history: could not schedule a title")
            return saved
        except ConversationFull:
            logger.warning(
                "chat history: conversation %s filled up during the request", self.conversation_id
            )
        except Exception:
            logger.exception(
                "chat history: could not save the turn (conversation %s)", self.conversation_id
            )
        return {"history_saved": False, "conversation_id": self.conversation_id}

    def _expire_old(self, store: ChatStore) -> None:
        try:
            store.purge_expired(self.settings.chat_history_retention_days)
        except Exception:
            logger.exception("chat history: retention purge failed")


TRACE_STEPS = 40
TRACE_STEP_CHARS = 500


def bounded_trace(trace: list[str]) -> list[str]:
    """An agent's step log, small enough to keep with the answer (the full one is in MLflow, linked by trace id)."""
    kept = [
        step if len(step) <= TRACE_STEP_CHARS else step[: TRACE_STEP_CHARS - 1] + "…"
        for step in trace[:TRACE_STEPS]
    ]
    if len(trace) > TRACE_STEPS:
        kept.append(f"… {len(trace) - TRACE_STEPS} more steps (see the MLflow trace)")
    return kept
