"""Saved chat conversations in PostgreSQL: two tables, bound to one organization.

``chat_conversations`` holds one row per conversation (owner, title, message count); ``chat_messages`` holds one row
per message, with a JSONB ``metadata`` column for what describes the answer (model, tokens, trace id, ...). A JSONB
array per conversation would be rewritten on every turn and could not be paged, ordered or deleted per message.

Two rules keep it safe:

* **Owner-scoped, tenant-bound.** The store is bound to one organization; a conversation of another organization does
  not exist here. Who may read or write a conversation is decided by ``authorize()`` before the store is asked
  (documents/chat_history.md); the store only filters listings by owner.
* **Turns are appended under the conversation's row lock**, so two requests on one conversation get consecutive
  sequence numbers and the message cap is exact.

The connection is in autocommit mode and writes use an explicit transaction: a plain read can never leave a
transaction open holding locks (the document store learned that the hard way).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ai_engineer_lab.core._types import is_real_number
from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.CHAT_STORE_SETUP
TITLE_CHARS = 80
PURGE_BATCH = 200
# Which API a turn came through. A real column, not a value inside the JSONB: tenant-wide usage questions ("how many
# agent answers did this organization get last week?") group and filter on it, and PostgreSQL can index it.
DOCUMENTS = "documents"  # questions asked of the document library: saved here, but listed apart from chat and agent runs
SOURCES = ("chat", "agent", DOCUMENTS)


MAX_BOOKMARKS = 100  # per person, per conversation: a marker is a few words, not a copy of the chat


class ConversationFull(ValueError):
    """The conversation reached its message cap: the next turn would not fit."""


class BookmarkLimit(ValueError):
    """The person already has as many bookmarks in this conversation as are allowed."""


@dataclass(frozen=True)
class Bookmark:
    seq: int  # the question's place in the conversation
    content: str  # the question, in full
    created_at: datetime


@dataclass(frozen=True)
class Conversation:
    id: str
    owner_id: str
    title: str
    message_count: int
    created_at: datetime
    updated_at: datetime
    origin: str | None = None  # the source of its first turn; None until it has one
    # True once anyone besides the owner was given access: it then has a resource in WorkOS (docs/conversation_sharing.md).
    shared: bool = False
    # Set for a channel: a conversation that belongs to a workspace and is shared by all its members (docs/channels.md).
    # None for a personal conversation, which is everything that existed before channels.
    project_id: str | None = None


@dataclass(frozen=True)
class StoredMessage:
    seq: int
    role: str
    content: str
    metadata: dict[str, Any]
    created_at: datetime
    source: str = "chat"
    agent: str | None = None
    author_id: str | None = None  # who asked (a question row); None on an answer
    author_email: str | None = None


def title_from(text: str) -> str:
    """A short title from the first question: one line, trimmed, with an ellipsis when cut."""
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= TITLE_CHARS else one_line[: TITLE_CHARS - 1].rstrip() + "…"


class ChatStore:
    def __init__(
        self,
        connection: psycopg.Connection[Any],
        tenant_id: str,
        *,
        max_messages: int = 400,
        max_message_chars: int = 20_000,
    ) -> None:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        self.connection = connection
        self.tenant_id = tenant_id
        self.max_messages = max_messages
        self.max_message_chars = max_message_chars

    # ── schema ───────────────────────────────────────────────────────────────

    def _allow_documents(self, table: str, constraint: str, column: str) -> None:
        """Widen an older ``CHECK (column IN ('chat', 'agent'))`` so it also accepts 'documents'.

        Idempotent: it reads the constraint's current definition and does nothing when 'documents' is already allowed.
        The wider check is added ``NOT VALID``: every existing row already satisfies it, so Postgres need not scan the
        table (and hold a heavy lock) to prove that, and it still checks every new row. Runs inside ``setup``'s
        transaction, under its advisory lock.
        """
        row = self.connection.execute(
            """
            SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint
            WHERE conrelid = to_regclass(%s) AND conname = %s
            """,
            (table, constraint),
        ).fetchone()
        if row is not None and DOCUMENTS in row["definition"]:
            return
        if row is not None:
            self.connection.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
        values = ", ".join(f"'{s}'" for s in SOURCES)
        self.connection.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {constraint} CHECK ({column} IN ({values})) NOT VALID"
        )

    def setup(self) -> None:
        with self.connection.transaction():
            # Serialise first-run DDL across API replicas; released when this transaction ends.
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_conversations (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    origin TEXT CHECK (origin IN ('chat', 'agent', 'documents')),
                    message_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, id)
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    source TEXT NOT NULL DEFAULT 'chat' CHECK (source IN ('chat', 'agent', 'documents')),
                    user_id TEXT,
                    user_email TEXT,
                    user_role TEXT,
                    agent TEXT,
                    model TEXT,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    total_tokens INTEGER,
                    tokens_estimated BOOLEAN,
                    cached BOOLEAN,
                    latency_ms INTEGER,
                    cost_usd NUMERIC(14, 8),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, conversation_id, seq),
                    FOREIGN KEY (tenant_id, conversation_id)
                        REFERENCES chat_conversations (tenant_id, id) ON DELETE CASCADE
                )
                """
            )
            # Tables created before these columns existed: add them in place. Every earlier row came through /chat
            # (the agent route did not save anything yet), which is exactly what the defaults say.
            had_origin = self.connection.execute(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'chat_conversations' AND column_name = 'origin'
                """
            ).fetchone()
            self.connection.execute(
                """
                ALTER TABLE chat_conversations
                    ADD COLUMN IF NOT EXISTS origin TEXT CHECK (origin IN ('chat', 'agent', 'documents'))
                """
            )
            if not had_origin:
                # Conversations saved before the column existed all came through /chat.
                self.connection.execute(
                    "UPDATE chat_conversations SET origin = 'chat' WHERE origin IS NULL AND message_count > 0"
                )
            self.connection.execute(
                """
                ALTER TABLE chat_conversations ADD COLUMN IF NOT EXISTS shared_at TIMESTAMPTZ
                """
            )
            self.connection.execute(
                """
                ALTER TABLE chat_conversations ADD COLUMN IF NOT EXISTS project_id TEXT
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS chat_conversations_project_idx
                ON chat_conversations (tenant_id, project_id, updated_at DESC, id DESC)
                WHERE project_id IS NOT NULL
                """
            )
            self.connection.execute(
                """
                ALTER TABLE chat_messages
                    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'chat'
                        CHECK (source IN ('chat', 'agent', 'documents')),
                    ADD COLUMN IF NOT EXISTS user_id TEXT,
                    ADD COLUMN IF NOT EXISTS user_email TEXT,
                    ADD COLUMN IF NOT EXISTS user_role TEXT,
                    ADD COLUMN IF NOT EXISTS agent TEXT,
                    ADD COLUMN IF NOT EXISTS model TEXT,
                    ADD COLUMN IF NOT EXISTS input_tokens INTEGER,
                    ADD COLUMN IF NOT EXISTS output_tokens INTEGER,
                    ADD COLUMN IF NOT EXISTS total_tokens INTEGER,
                    ADD COLUMN IF NOT EXISTS tokens_estimated BOOLEAN,
                    ADD COLUMN IF NOT EXISTS cached BOOLEAN,
                    ADD COLUMN IF NOT EXISTS latency_ms INTEGER,
                    ADD COLUMN IF NOT EXISTS cost_usd NUMERIC(14, 8)
                """
            )
            # Tables that already existed carry the old two-value checks, and ADD COLUMN IF NOT EXISTS does not touch them.
            self._allow_documents("chat_conversations", "chat_conversations_origin_check", "origin")
            self._allow_documents("chat_messages", "chat_messages_source_check", "source")
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS chat_messages_usage_idx
                ON chat_messages (tenant_id, source, created_at)
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS chat_messages_user_usage_idx
                ON chat_messages (tenant_id, user_id, created_at)
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS chat_conversations_owner_idx
                ON chat_conversations (tenant_id, owner_id, updated_at DESC, id DESC)
                """
            )
            # A bookmark is one person's marker on one message of one conversation. It hangs off the message row, so it goes
            # when the conversation does (deleted, erased, expired), and each reader of a shared conversation has their own.
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_bookmarks (
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    user_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, conversation_id, seq, user_id),
                    FOREIGN KEY (tenant_id, conversation_id, seq)
                        REFERENCES chat_messages (tenant_id, conversation_id, seq) ON DELETE CASCADE
                )
                """
            )

    # ── conversations ────────────────────────────────────────────────────────

    def create_conversation(
        self,
        owner_id: str,
        title: str = "",
        *,
        project_id: str | None = None,
        conversation_id: str | None = None,
        origin: str | None = None,
    ) -> Conversation:
        """A personal conversation, or (with ``project_id``) a channel of that workspace. ``conversation_id`` lets the caller
        choose the id (one it already told MLflow about); left out, one is made. ``origin`` fixes its kind at birth (the
        Documents screen passes 'documents'), so it is never listed as a chat even if its first turn fails to save; left
        out, the first turn decides."""
        if origin is not None and origin not in SOURCES:
            raise ValueError(f"origin must be one of {SOURCES}, not {origin!r}")
        conversation_id = conversation_id or uuid.uuid4().hex
        with self.connection.transaction():
            row = self.connection.execute(
                """
                INSERT INTO chat_conversations (tenant_id, id, owner_id, title, project_id, origin)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
                """,
                (
                    self.tenant_id,
                    conversation_id,
                    owner_id,
                    title_from(title) if title else "",
                    project_id,
                    origin,
                ),
            ).fetchone()
        assert row is not None
        return _conversation(row)

    def get_conversation(self, conversation_id: str) -> Conversation:
        """A personal conversation. A channel is *not found* here, so no route written for personal conversations can
        ever reach one: a channel is reached only through ``get_channel``, behind the workspace's permissions."""
        row = self.connection.execute(
            """
            SELECT id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
            FROM chat_conversations WHERE tenant_id = %s AND id = %s AND project_id IS NULL
            """,
            (self.tenant_id, conversation_id),
        ).fetchone()
        if row is None:
            raise KeyError(conversation_id)
        return _conversation(row)

    def get_channel(self, channel_id: str) -> Conversation:
        row = self.connection.execute(
            """
            SELECT id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
            FROM chat_conversations WHERE tenant_id = %s AND id = %s AND project_id IS NOT NULL
            """,
            (self.tenant_id, channel_id),
        ).fetchone()
        if row is None:
            raise KeyError(channel_id)
        return _conversation(row)

    def list_channels(self, project_id: str, *, limit: int = 200) -> list[Conversation]:
        """The channels of one workspace, most recently active first."""
        rows = self.connection.execute(
            """
            SELECT id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
            FROM chat_conversations WHERE tenant_id = %s AND project_id = %s
            ORDER BY updated_at DESC, id DESC LIMIT %s
            """,
            (self.tenant_id, project_id, max(1, min(limit, 500))),
        ).fetchall()
        return [_conversation(r) for r in rows]

    def channel_ids(self, project_id: str | None = None) -> list[str]:
        """The ids of every channel of the organization (or of one workspace): what the cleanup of WorkOS leftovers
        compares against."""
        rows = self.connection.execute(
            """
            SELECT id FROM chat_conversations
            WHERE tenant_id = %s AND project_id IS NOT NULL AND (%s::text IS NULL OR project_id = %s)
            """,
            (self.tenant_id, project_id, project_id),
        ).fetchall()
        return [r["id"] for r in rows]

    def list_conversations(
        self, owner_id: str, *, limit: int = 50, before: datetime | None = None,
        before_id: str | None = None, query: str = "", shared_ids: list[str] | None = None,
        documents: bool = False,
    ) -> list[Conversation]:
        """The owner's conversations, most recently active first; ``before`` pages by ``updated_at``.

        ``documents`` picks the kind: False is chat and agent conversations (what the chat screen lists, with
        documents conversations left out), True is only the conversations about documents (the Documents screen).
        A conversation with no turn yet has no origin and counts as an ordinary one.
        """
        rows = self.connection.execute(
            """
            SELECT id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
            FROM chat_conversations
            WHERE tenant_id = %s AND project_id IS NULL
              AND ((%s::text[] IS NULL AND owner_id = %s)
                OR (id = ANY(%s) AND owner_id <> %s AND shared_at IS NOT NULL))
              AND (%s::timestamptz IS NULL OR updated_at < %s OR (updated_at = %s AND id < %s))
              AND strpos(lower(title), lower(%s)) > 0
              AND ((%s AND origin = 'documents') OR (NOT %s AND origin IS DISTINCT FROM 'documents'))
            ORDER BY updated_at DESC, id DESC LIMIT %s
            """,
            (self.tenant_id, shared_ids, owner_id, shared_ids, owner_id,
             before, before, before, before_id, query, documents, documents, max(1, min(limit, 200))),
        ).fetchall()
        return [_conversation(r) for r in rows]

    def get_many(self, conversation_ids: list[str]) -> list[Conversation]:
        """These conversations of this organization (others are simply absent), most recently active first."""
        if not conversation_ids:
            return []
        rows = self.connection.execute(
            """
            SELECT id, owner_id, title, origin, message_count, created_at, updated_at,
                   (shared_at IS NOT NULL) AS shared, project_id
            FROM chat_conversations
            WHERE tenant_id = %s AND id = ANY(%s) AND project_id IS NULL
            ORDER BY updated_at DESC, id DESC
            """,
            (self.tenant_id, conversation_ids[:500]),
        ).fetchall()
        return [_conversation(r) for r in rows]

    def mark_shared(self, conversation_id: str) -> None:
        """Remember that this conversation has a resource in WorkOS (kept once set: cleanup needs it)."""
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE chat_conversations SET shared_at = COALESCE(shared_at, now())
                WHERE tenant_id = %s AND id = %s
                """,
                (self.tenant_id, conversation_id),
            )

    def shared_ids(self, owner_id: str | None = None) -> list[str]:
        """The shared personal conversations of this organization, or only those of ``owner_id``.

        Workspace channels (``project_id IS NOT NULL``) are excluded so erasing a user's personal
        conversations never drops a channel's WorkOS resource.
        """
        rows = self.connection.execute(
            """
            SELECT id FROM chat_conversations
            WHERE tenant_id = %s AND project_id IS NULL AND shared_at IS NOT NULL
              AND (%s::text IS NULL OR owner_id = %s)
            """,
            (self.tenant_id, owner_id, owner_id),
        ).fetchall()
        return [r["id"] for r in rows]

    def rename(self, conversation_id: str, title: str) -> Conversation:
        with self.connection.transaction():
            row = self.connection.execute(
                """
                UPDATE chat_conversations SET title = %s
                WHERE tenant_id = %s AND id = %s
                RETURNING id, owner_id, title, origin, message_count, created_at, updated_at,
                       (shared_at IS NOT NULL) AS shared, project_id
                """,
                (title_from(title), self.tenant_id, conversation_id),
            ).fetchone()
        if row is None:
            raise KeyError(conversation_id)
        return _conversation(row)

    def set_generated_title(self, conversation_id: str, title: str, *, replacing: str) -> bool:
        """Give a conversation its model-written title, but only if it still has the title it started with.

        Compare-and-set: a person who renamed the conversation in the meantime keeps their name, and a title is never
        written twice. Returns whether it was written. Leaves ``updated_at`` alone, so a new title does not make an old
        conversation look recently active.
        """
        with self.connection.transaction():
            row = self.connection.execute(
                "UPDATE chat_conversations SET title = %s WHERE tenant_id = %s AND id = %s AND title = %s RETURNING id",
                (title_from(title), self.tenant_id, conversation_id, replacing),
            ).fetchone()
        return row is not None

    def delete(self, conversation_id: str) -> bool:
        with self.connection.transaction():
            result = self.connection.execute(
                "DELETE FROM chat_conversations WHERE tenant_id = %s AND id = %s",
                (self.tenant_id, conversation_id),
            )
        return result.rowcount == 1

    def erase_owned_by(self, owner_id: str) -> int:
        """Delete this person's personal conversations (returns how many). Channels belong to their workspace, so they
        stay, but nothing in them says who the person was any more: their questions lose the author and a channel they
        created loses its creator."""
        with self.connection.transaction():
            result = self.connection.execute(
                "DELETE FROM chat_conversations WHERE tenant_id = %s AND owner_id = %s AND project_id IS NULL",
                (self.tenant_id, owner_id),
            )
            self.connection.execute(
                """
                UPDATE chat_messages SET user_id = NULL, user_email = NULL
                WHERE tenant_id = %s AND user_id = %s AND conversation_id IN (
                    SELECT id FROM chat_conversations WHERE tenant_id = %s AND project_id IS NOT NULL
                )
                """,
                (self.tenant_id, owner_id, self.tenant_id),
            )
            self.connection.execute(
                """
                UPDATE chat_conversations SET owner_id = 'erased'
                WHERE tenant_id = %s AND owner_id = %s AND project_id IS NOT NULL
                """,
                (self.tenant_id, owner_id),
            )
        return int(result.rowcount)

    def purge_expired(self, retention_days: float) -> int:
        """Delete this organization's personal conversations idle for longer than ``retention_days`` (at most one
        batch). A channel is not expired by idleness: it is a workspace's and ends when someone deletes it."""
        if retention_days <= 0:
            return 0
        with self.connection.transaction():
            result = self.connection.execute(
                """
                DELETE FROM chat_conversations WHERE tenant_id = %s AND id IN (
                    SELECT id FROM chat_conversations
                    WHERE tenant_id = %s AND project_id IS NULL
                      AND updated_at < now() - (%s * interval '1 day')
                    ORDER BY updated_at LIMIT %s
                )
                """,
                (self.tenant_id, self.tenant_id, retention_days, PURGE_BATCH),
            )
        return int(result.rowcount)

    # ── messages ─────────────────────────────────────────────────────────────

    def messages(
        self, conversation_id: str, *, limit: int = 100, before_seq: int | None = None
    ) -> list[StoredMessage]:
        """A window of the conversation, oldest first: the newest ``limit`` messages, or those before ``before_seq``."""
        rows = self.connection.execute(
            """
            SELECT seq, role, content, source, agent, metadata, created_at, user_id, user_email FROM (
                SELECT seq, role, content, source, agent, metadata, created_at, user_id, user_email
                FROM chat_messages
                WHERE tenant_id = %s AND conversation_id = %s AND (%s::int IS NULL OR seq < %s)
                ORDER BY seq DESC LIMIT %s
            ) newest ORDER BY seq
            """,
            (self.tenant_id, conversation_id, before_seq, before_seq, max(1, min(limit, 400))),
        ).fetchall()
        return [_message(r) for r in rows]

    def messages_after(
        self, conversation_id: str, after_seq: int, *, limit: int = 100
    ) -> list[StoredMessage]:
        """The messages newer than ``after_seq``, oldest first: what a screen that is already showing a conversation
        asks for to catch up."""
        rows = self.connection.execute(
            """
            SELECT seq, role, content, source, agent, metadata, created_at, user_id, user_email
            FROM chat_messages
            WHERE tenant_id = %s AND conversation_id = %s AND seq > %s
            ORDER BY seq LIMIT %s
            """,
            (self.tenant_id, conversation_id, after_seq, max(1, min(limit, 400))),
        ).fetchall()
        return [_message(r) for r in rows]

    # ── bookmarks ────────────────────────────────────────────────

    def add_bookmark(self, conversation_id: str, seq: int, user_id: str) -> Bookmark:
        """Mark the question at ``seq`` for ``user_id`` (marking it again changes nothing). Only a question can be marked:
        ``KeyError`` when there is no such message or it is an answer; ``BookmarkLimit`` past ``MAX_BOOKMARKS``."""
        with self.connection.transaction():
            asked = self.connection.execute(
                """
                SELECT role FROM chat_messages
                WHERE tenant_id = %s AND conversation_id = %s AND seq = %s
                """,
                (self.tenant_id, conversation_id, seq),
            ).fetchone()
            if asked is None or asked["role"] != "user":
                raise KeyError(seq)
            inserted = self.connection.execute(
                """
                INSERT INTO chat_bookmarks (tenant_id, conversation_id, seq, user_id)
                VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
                """,
                (self.tenant_id, conversation_id, seq, user_id),
            ).rowcount
            if inserted:
                held = self.connection.execute(
                    """
                    SELECT count(*) AS held FROM chat_bookmarks
                    WHERE tenant_id = %s AND conversation_id = %s AND user_id = %s
                    """,
                    (self.tenant_id, conversation_id, user_id),
                ).fetchone()
                if held is not None and int(held["held"]) > MAX_BOOKMARKS:
                    raise BookmarkLimit(MAX_BOOKMARKS)  # rolls the insert back
        return next(b for b in self.bookmarks(conversation_id, user_id) if b.seq == seq)

    def remove_bookmark(self, conversation_id: str, seq: int, user_id: str) -> bool:
        """Take the marker off (False when there was none: removing twice is not an error)."""
        with self.connection.transaction():
            result = self.connection.execute(
                """
                DELETE FROM chat_bookmarks
                WHERE tenant_id = %s AND conversation_id = %s AND seq = %s AND user_id = %s
                """,
                (self.tenant_id, conversation_id, seq, user_id),
            )
        return bool(result.rowcount)

    def bookmarks(self, conversation_id: str, user_id: str) -> list[Bookmark]:
        """``user_id``'s bookmarked questions in this conversation, in the order they were asked. Only their own."""
        rows = self.connection.execute(
            """
            SELECT b.seq, m.content, b.created_at
            FROM chat_bookmarks b
            JOIN chat_messages m
              ON m.tenant_id = b.tenant_id AND m.conversation_id = b.conversation_id AND m.seq = b.seq
            WHERE b.tenant_id = %s AND b.conversation_id = %s AND b.user_id = %s
            ORDER BY b.seq
            """,
            (self.tenant_id, conversation_id, user_id),
        ).fetchall()
        return [Bookmark(int(r["seq"]), r["content"], r["created_at"]) for r in rows]

    def recent_turns(self, conversation_id: str, limit: int) -> list[dict[str, str]]:
        """The newest ``limit`` messages as role/content pairs, oldest first: what the model is sent."""
        return [
            {"role": m.role, "content": m.content}
            for m in self.messages(conversation_id, limit=limit)
        ]

    def append_turn(
        self,
        conversation_id: str,
        *,
        user_text: str,
        assistant_text: str,
        user_metadata: dict[str, Any] | None = None,
        assistant_metadata: dict[str, Any] | None = None,
        source: str = "chat",
        user_id: str | None = None,
        user_email: str | None = None,
        user_role: str | None = None,
    ) -> tuple[int, int]:
        """Add a question and its answer; returns their sequence numbers. Raises ``ConversationFull`` at the cap.

        ``source`` says which API the turn came through (``chat`` or ``agent``) and ``user_id``/``user_email`` who
        asked (with their organization role); all are recorded on both messages. What describes the answer stays whole in the JSONB ``metadata``
        and is also copied into typed columns on the assistant's row (agent, model, input/output/total tokens,
        whether the count is an estimate, whether it came from the cache, latency, cost in USD), which is what tenant-wide
        usage queries read: docs/chat_history.md has examples.
        """
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, not {source!r}")
        pair = [
            ("user", *self._clip(user_text), user_metadata or {}),
            ("assistant", *self._clip(assistant_text), assistant_metadata or {}),
        ]
        with self.connection.transaction():
            row = self.connection.execute(
                """
                SELECT message_count, title FROM chat_conversations
                WHERE tenant_id = %s AND id = %s FOR UPDATE
                """,
                (self.tenant_id, conversation_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            count = int(row["message_count"])
            if count + 2 > self.max_messages:
                raise ConversationFull(conversation_id)
            seqs = []
            for offset, (role, content, truncated, metadata) in enumerate(pair, start=1):
                seq = count + offset
                seqs.append(seq)
                measures = _measures(metadata) if role == "assistant" else _NO_MEASURES
                self.connection.execute(
                    """
                    INSERT INTO chat_messages (
                        tenant_id, conversation_id, seq, role, content, metadata, source, user_id, user_email,
                        user_role, agent, model, input_tokens, output_tokens, total_tokens, tokens_estimated,
                        cached, latency_ms, cost_usd
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.tenant_id,
                        conversation_id,
                        seq,
                        role,
                        content,
                        Jsonb({**metadata, **({"truncated": True} if truncated else {})}),
                        source,
                        user_id,
                        user_email,
                        user_role,
                        *measures,
                    ),
                )
            self.connection.execute(
                """
                UPDATE chat_conversations
                SET message_count = %s, updated_at = now(),
                    title = CASE WHEN title = '' THEN %s ELSE title END,
                    origin = COALESCE(origin, %s)
                WHERE tenant_id = %s AND id = %s
                """,
                (count + 2, title_from(pair[0][1]), source, self.tenant_id, conversation_id),
            )
        return seqs[0], seqs[1]

    def _clip(self, text: str) -> tuple[str, bool]:
        if len(text) <= self.max_message_chars:
            return text, False
        return text[: self.max_message_chars - 1] + "…", True


def _conversation(row: dict[str, Any]) -> Conversation:
    return Conversation(
        id=row["id"],
        owner_id=row["owner_id"],
        title=row["title"],
        message_count=int(row["message_count"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        origin=row.get("origin"),
        shared=bool(row.get("shared", False)),
        project_id=row.get("project_id"),
    )


_NO_MEASURES: tuple[Any, ...] = (None,) * 9


def _measures(metadata: dict[str, Any]) -> tuple[Any, ...]:
    """What describes an answer, as the typed columns hold it: agent, model, input, output and total tokens,
    whether the tokens are an estimate, whether the answer came from the cache, latency in milliseconds and the
    cost in USD (None when the model has no price: an unknown price is not a free one)."""

    def text(value: Any) -> str | None:
        return value if isinstance(value, str) and value else None

    def number(value: Any) -> float | None:
        return float(value) if is_real_number(value) and math.isfinite(value) else None

    def whole(value: Any) -> int | None:
        n = number(value)
        return None if n is None else int(n)

    def flag(value: Any) -> bool | None:
        return value if isinstance(value, bool) else None

    latency, cost = number(metadata.get("latency_s")), number(metadata.get("cost_usd"))
    return (
        text(metadata.get("agent")),
        text(metadata.get("model")),
        whole(metadata.get("input_tokens")),
        whole(metadata.get("output_tokens")),
        whole(metadata.get("total_tokens")),
        flag(metadata.get("tokens_estimated")),
        flag(metadata.get("cached")),
        None if latency is None else round(latency * 1000),
        None if cost is None else round(cost, 8),
    )


def _message(row: dict[str, Any]) -> StoredMessage:
    return StoredMessage(
        seq=int(row["seq"]),
        role=row["role"],
        content=row["content"],
        metadata=dict(row["metadata"] or {}),
        created_at=row["created_at"],
        source=row.get("source") or "chat",
        agent=row.get("agent"),
        author_id=row.get("user_id"),
        author_email=row.get("user_email"),
    )


@contextmanager
def postgres_chat_store(
    tenant_id: str, settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[ChatStore]:
    cfg = settings or get_settings()
    with open_store_connection(cfg, conn_string) as connection:
        store = ChatStore(
            connection,
            tenant_id,
            max_messages=cfg.chat_history_max_messages,
            max_message_chars=cfg.chat_history_max_message_chars,
        )
        ensure_ready("chat_store", connection, store.setup)
        yield store
