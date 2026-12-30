"""What a workspace owner may read of their members' chats, and the log of every time they did (docs/access_requests.md).

The platform is for work, so a workspace owner may check that a member did not misuse the workspace's agents. This is
deliberately narrow:

* only the **turns answered by one of the workspace's own agents** are visible, never a member's other chats or the rest of
  a conversation that used another agent;
* the list shows who, which agent, how many turns and when, and **no text**; reading the questions and answers is opening
  the conversation, and opening it is **logged** (who, whose chat, which workspace, how many turns, when);
* members can ask who has opened their chats (``reviews_of_member``), and administrators can read the whole log.

It reads the same ``chat_conversations`` / ``chat_messages`` rows the chat history writes, on the same connection; channels
(rows with a ``project_id``) are never included. Stored text is already redacted the way ``chat_history_redact_stored``
says.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from ai_engineer_lab.persistence._db import ensure_ready
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.CHAT_REVIEW_SETUP
MAX_PAGE = 100


@dataclass(frozen=True)
class AgentChat:
    conversation_id: str
    member_id: str
    member_email: str | None
    agents: list[str]
    turns: int
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True)
class ReviewedTurn:
    seq: int
    agent: str
    question: str | None
    answer: str
    created_at: datetime


@dataclass(frozen=True)
class MonitoredChat:
    """A personal conversation as an administrator sees it in the list (title included: administrators read everything)."""

    conversation_id: str
    member_id: str
    member_email: str | None
    title: str
    messages: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MonitoredMessage:
    seq: int
    role: str
    content: str
    agent: str | None
    created_at: datetime


@dataclass(frozen=True)
class ReviewEntry:
    id: str
    reviewer_id: str
    reviewer_email: str | None
    project_id: (
        str | None
    )  # None: an administrator reading a conversation in the whole organization
    conversation_id: str
    member_id: str
    turns_shown: int
    viewed_at: datetime
    action: str = "opened"  # "opened", or "deleted": an administrator removed the conversation


_ENTRY = "id, reviewer_id, reviewer_email, project_id, conversation_id, member_id, turns_shown, viewed_at, action"


def _entry(row: dict[str, Any]) -> ReviewEntry:
    return ReviewEntry(**{name: row[name] for name in ReviewEntry.__dataclass_fields__})


class ChatReview:
    def __init__(self, connection: psycopg.Connection[Any], tenant_id: str) -> None:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        self.connection = connection
        self.tenant_id = tenant_id

    @classmethod
    def ready(cls, connection: psycopg.Connection[Any], tenant_id: str) -> ChatReview:
        """A ChatReview whose table exists (created once per database in this process)."""
        review = cls(connection, tenant_id)
        ensure_ready("chat_review", connection, review.setup)
        return review

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_review_log (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    reviewer_email TEXT,
                    project_id TEXT,
                    conversation_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    turns_shown INTEGER NOT NULL,
                    viewed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, id)
                )
                """
            )
            self.connection.execute(
                "ALTER TABLE chat_review_log ALTER COLUMN project_id DROP NOT NULL"
            )
            self.connection.execute(
                "ALTER TABLE chat_review_log ADD COLUMN IF NOT EXISTS action TEXT NOT NULL DEFAULT 'opened'"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS chat_review_log_member_idx "
                "ON chat_review_log (tenant_id, member_id, viewed_at DESC)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS chat_review_log_project_idx "
                "ON chat_review_log (tenant_id, project_id, viewed_at DESC)"
            )

    # ── reading ──────────────────────────────────────────────────────────────

    def chats(
        self,
        agent_names: list[str],
        *,
        member_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentChat]:
        """Conversations that have at least one turn answered by one of ``agent_names``, newest activity first.
        No text: who, which agents, how many such turns, when."""
        if not agent_names:
            return []
        rows = self.connection.execute(
            """
            SELECT c.id AS conversation_id, c.owner_id AS member_id,
                   (SELECT u.user_email FROM chat_messages u
                     WHERE u.tenant_id = c.tenant_id AND u.conversation_id = c.id AND u.user_email IS NOT NULL
                     LIMIT 1) AS member_email,
                   array_agg(DISTINCT m.agent ORDER BY m.agent) AS agents,
                   count(*) AS turns, min(m.created_at) AS first_at, max(m.created_at) AS last_at
            FROM chat_conversations c
            JOIN chat_messages m ON m.tenant_id = c.tenant_id AND m.conversation_id = c.id
            WHERE c.tenant_id = %s AND c.project_id IS NULL AND m.role = 'assistant' AND m.agent = ANY(%s)
              AND (%s::text IS NULL OR c.owner_id = %s)
            GROUP BY c.tenant_id, c.id, c.owner_id
            ORDER BY max(m.created_at) DESC, c.id
            LIMIT %s OFFSET %s
            """,
            (
                self.tenant_id,
                agent_names,
                member_id,
                member_id,
                min(max(limit, 1), MAX_PAGE),
                max(offset, 0),
            ),
        ).fetchall()
        return [AgentChat(**{k: r[k] for k in AgentChat.__dataclass_fields__}) for r in rows]

    def owner_of(self, conversation_id: str) -> tuple[str, str | None] | None:
        """(member id, email) of a personal conversation, or None (no such conversation, or it is a channel)."""
        row = self.connection.execute(
            """
            SELECT c.owner_id,
                   (SELECT u.user_email FROM chat_messages u
                     WHERE u.tenant_id = c.tenant_id AND u.conversation_id = c.id AND u.user_email IS NOT NULL
                     LIMIT 1) AS email
            FROM chat_conversations c
            WHERE c.tenant_id = %s AND c.id = %s AND c.project_id IS NULL
            """,
            (self.tenant_id, conversation_id),
        ).fetchone()
        return (row["owner_id"], row["email"]) if row else None

    def turns(self, conversation_id: str, agent_names: list[str]) -> list[ReviewedTurn]:
        """Only the turns answered by one of ``agent_names``: each answer with the question that came just before it."""
        if not agent_names:
            return []
        rows = self.connection.execute(
            """
            SELECT a.seq, a.agent, a.content AS answer, a.created_at, q.content AS question
            FROM chat_messages a
            LEFT JOIN chat_messages q ON q.tenant_id = a.tenant_id AND q.conversation_id = a.conversation_id
                                      AND q.seq = a.seq - 1 AND q.role = 'user'
            WHERE a.tenant_id = %s AND a.conversation_id = %s AND a.role = 'assistant' AND a.agent = ANY(%s)
            ORDER BY a.seq
            """,
            (self.tenant_id, conversation_id, agent_names),
        ).fetchall()
        return [ReviewedTurn(**{k: r[k] for k in ReviewedTurn.__dataclass_fields__}) for r in rows]

    # ── an administrator monitors everything ─────────────────────────────────

    def monitored(
        self, *, member_id: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[MonitoredChat]:
        """Every personal conversation of the organization, newest activity first (channels are not included)."""
        rows = self.connection.execute(
            """
            SELECT c.id AS conversation_id, c.owner_id AS member_id,
                   (SELECT u.user_email FROM chat_messages u
                     WHERE u.tenant_id = c.tenant_id AND u.conversation_id = c.id AND u.user_email IS NOT NULL
                     LIMIT 1) AS member_email,
                   c.title, c.message_count AS messages, c.created_at, c.updated_at
            FROM chat_conversations c
            WHERE c.tenant_id = %s AND c.project_id IS NULL AND c.message_count > 0
              AND (%s::text IS NULL OR c.owner_id = %s)
            ORDER BY c.updated_at DESC, c.id LIMIT %s OFFSET %s
            """,
            (self.tenant_id, member_id, member_id, min(max(limit, 1), MAX_PAGE), max(offset, 0)),
        ).fetchall()
        return [
            MonitoredChat(**{k: r[k] for k in MonitoredChat.__dataclass_fields__}) for r in rows
        ]

    def all_messages(self, conversation_id: str) -> list[MonitoredMessage]:
        rows = self.connection.execute(
            "SELECT seq, role, content, agent, created_at FROM chat_messages "
            "WHERE tenant_id = %s AND conversation_id = %s ORDER BY seq",
            (self.tenant_id, conversation_id),
        ).fetchall()
        return [
            MonitoredMessage(**{k: r[k] for k in MonitoredMessage.__dataclass_fields__})
            for r in rows
        ]

    # ── the log ──────────────────────────────────────────────────────────────

    def record(
        self,
        *,
        reviewer_id: str,
        reviewer_email: str | None,
        project_id: str | None,
        conversation_id: str,
        member_id: str,
        turns_shown: int,
        action: str = "opened",
    ) -> ReviewEntry:
        row = self.connection.execute(
            f"""
            INSERT INTO chat_review_log (tenant_id, id, reviewer_id, reviewer_email, project_id, conversation_id,
                                         member_id, turns_shown, action)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {_ENTRY}
            """,
            (
                self.tenant_id,
                "rev_" + secrets.token_hex(8),
                reviewer_id,
                reviewer_email,
                project_id,
                conversation_id,
                member_id,
                turns_shown,
                action,
            ),
        ).fetchone()
        assert row is not None
        return _entry(row)

    def entries(
        self,
        *,
        project_id: str | None = None,
        member_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ReviewEntry]:
        rows = self.connection.execute(
            f"""
            SELECT {_ENTRY} FROM chat_review_log
            WHERE tenant_id = %s AND (%s::text IS NULL OR project_id = %s) AND (%s::text IS NULL OR member_id = %s)
            ORDER BY viewed_at DESC, id LIMIT %s OFFSET %s
            """,
            (
                self.tenant_id,
                project_id,
                project_id,
                member_id,
                member_id,
                min(max(limit, 1), MAX_PAGE),
                max(offset, 0),
            ),
        ).fetchall()
        return [_entry(r) for r in rows]
