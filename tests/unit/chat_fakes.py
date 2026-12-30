"""An in-memory ChatStore with the behaviour the chat and conversation routes rely on (shared by their unit tests)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from ai_engineer_lab.persistence.chat_store import (
    MAX_BOOKMARKS,
    Bookmark,
    BookmarkLimit,
    Conversation,
    ConversationFull,
    StoredMessage,
    title_from,
)


class MessageLog(dict[str, list[StoredMessage]]):
    """The stored messages by conversation, which can also be called like ChatStore.messages (newest window)."""

    def __call__(
        self, conversation_id: str, *, limit: int = 100, before_seq: int | None = None
    ) -> list[StoredMessage]:
        rows = [
            m for m in self.get(conversation_id, []) if before_seq is None or m.seq < before_seq
        ]
        return rows[-limit:]


class FakeStore:
    def __init__(self, tenant_id: str = "org_01ABC") -> None:
        self.tenant_id = tenant_id
        self.conversations: dict[str, Conversation] = {}
        self.messages = MessageLog()
        self.fail_on_append: Exception | None = None
        self.appended: list[dict] = []  # who and through which API each turn was saved for
        self.purged: list[float] = []
        self.max_messages = 400
        self.marked: dict[tuple[str, int, str], datetime] = {}  # (conversation, seq, person) -> when
        self._clock = 0

    def _now(self) -> datetime:
        self._clock += 1
        return datetime(2026, 10, 23, tzinfo=UTC).replace(microsecond=self._clock)

    # Off, a conversation gets the next counter id (tests read those ids); on, the id the caller chose, as the real store does.
    honour_chosen_ids = False

    def create_conversation(
        self,
        owner_id: str,
        title: str = "",
        *,
        conversation_id: str | None = None,
        origin: str | None = None,
    ) -> Conversation:
        now = self._now()
        conversation = Conversation(
            conversation_id
            if (conversation_id and self.honour_chosen_ids)
            else f"{len(self.conversations) + 1:032x}",
            owner_id,
            title_from(title) if title else "",
            0,
            now,
            now,
            origin=origin,
        )
        self.conversations[conversation.id] = conversation
        self.messages[conversation.id] = []
        return conversation

    def set_generated_title(self, conversation_id: str, title: str, *, replacing: str) -> bool:
        current = self.conversations.get(conversation_id)
        if current is None or current.title != replacing:
            return False
        self.conversations[conversation_id] = replace(current, title=title_from(title))
        return True

    def get_conversation(self, conversation_id: str) -> Conversation:
        if conversation_id not in self.conversations:
            raise KeyError(conversation_id)
        return self.conversations[conversation_id]

    def list_conversations(
        self,
        owner_id: str,
        *,
        limit: int = 50,
        before: datetime | None = None,
        before_id: str | None = None,
        query: str = "",
        shared_ids: list[str] | None = None,
        documents: bool = False,
    ):
        if shared_ids is None:
            mine = [c for c in self.conversations.values() if c.owner_id == owner_id]
        else:
            mine = [
                c
                for c in self.conversations.values()
                if c.id in shared_ids and c.owner_id != owner_id and c.shared
            ]
        # The kinds are kept apart, as the store does: chat and agent conversations in one list, documents in the other.
        mine = [c for c in mine if (c.origin == "documents") == documents]
        if before is not None:
            mine = [
                c
                for c in mine
                if c.updated_at < before or (c.updated_at == before and c.id < (before_id or ""))
            ]
        if query:
            mine = [c for c in mine if query.lower() in c.title.lower()]
        return sorted(mine, key=lambda c: (c.updated_at, c.id), reverse=True)[:limit]

    def recent_turns(self, conversation_id: str, limit: int) -> list[dict[str, str]]:
        return [
            {"role": m.role, "content": m.content} for m in self.messages[conversation_id][-limit:]
        ]

    def get_many(self, conversation_ids: list[str]) -> list[Conversation]:
        found = [self.conversations[i] for i in conversation_ids if i in self.conversations]
        return sorted(found, key=lambda c: (c.updated_at, c.id), reverse=True)

    def mark_shared(self, conversation_id: str) -> None:
        self.conversations[conversation_id] = replace(
            self.conversations[conversation_id], shared=True
        )

    def shared_ids(self, owner_id: str | None = None) -> list[str]:
        return [
            c.id
            for c in self.conversations.values()
            if c.shared and (owner_id is None or c.owner_id == owner_id)
        ]

    def rename(self, conversation_id: str, title: str) -> Conversation:
        conversation = self.get_conversation(conversation_id)
        self.conversations[conversation_id] = replace(conversation, title=title_from(title))
        return self.conversations[conversation_id]

    def delete(self, conversation_id: str) -> bool:
        self.messages.pop(conversation_id, None)
        self.marked = {k: v for k, v in self.marked.items() if k[0] != conversation_id}  # as the cascade does
        return self.conversations.pop(conversation_id, None) is not None

    def erase_owned_by(self, owner_id: str) -> int:
        mine = [c.id for c in self.conversations.values() if c.owner_id == owner_id]
        for conversation_id in mine:
            self.delete(conversation_id)
        return len(mine)

    def append_turn(
        self,
        conversation_id,
        *,
        user_text,
        assistant_text,
        user_metadata=None,
        assistant_metadata=None,
        source="chat",
        user_id=None,
        user_email=None,
        user_role=None,
    ):
        self.appended.append(
            {"source": source, "user_id": user_id, "user_email": user_email, "user_role": user_role}
        )
        if self.fail_on_append:
            raise self.fail_on_append
        existing = self.messages[conversation_id]
        if len(existing) + 2 > self.max_messages:
            raise ConversationFull(conversation_id)
        now = self._now()
        for role, content, meta in (
            ("user", user_text, user_metadata or {}),
            ("assistant", assistant_text, assistant_metadata or {}),
        ):
            existing.append(
                StoredMessage(
                    len(existing) + 1,
                    role,
                    content,
                    meta,
                    now,
                    source=source,
                    agent=meta.get("agent") if role == "assistant" else None,
                )
            )
        conversation = self.conversations[conversation_id]
        self.conversations[conversation_id] = replace(
            conversation,
            message_count=len(existing),
            updated_at=now,
            origin=conversation.origin or source,
            title=conversation.title or title_from(user_text),
        )
        return len(existing) - 1, len(existing)

    def add_bookmark(self, conversation_id: str, seq: int, user_id: str) -> Bookmark:
        asked = [m for m in self.messages.get(conversation_id, []) if m.seq == seq]
        if not asked or asked[0].role != "user":
            raise KeyError(seq)
        key = (conversation_id, seq, user_id)
        if key not in self.marked:
            held = [k for k in self.marked if k[0] == conversation_id and k[2] == user_id]
            if len(held) >= MAX_BOOKMARKS:
                raise BookmarkLimit(MAX_BOOKMARKS)
            self.marked[key] = self._now()
        return Bookmark(seq, asked[0].content, self.marked[key])

    def remove_bookmark(self, conversation_id: str, seq: int, user_id: str) -> bool:
        return self.marked.pop((conversation_id, seq, user_id), None) is not None

    def bookmarks(self, conversation_id: str, user_id: str) -> list[Bookmark]:
        by_seq = {m.seq: m for m in self.messages.get(conversation_id, [])}
        return [
            Bookmark(seq, by_seq[seq].content, at)
            for (conv, seq, person), at in sorted(self.marked.items(), key=lambda item: item[0][1])
            if conv == conversation_id and person == user_id and seq in by_seq
        ]

    def purge_expired(self, retention_days: float) -> int:
        self.purged.append(retention_days)
        return 0
