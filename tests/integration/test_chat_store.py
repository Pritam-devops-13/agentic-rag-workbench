"""Saved conversations against a real PostgreSQL (the disposable stack; see tests/integration/conftest.py)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from ai_engineer_lab.persistence.chat_store import (
    MAX_BOOKMARKS,
    BookmarkLimit,
    ChatStore,
    ConversationFull,
)

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def dsn(it_postgres) -> Iterator[str]:
    from psycopg.conninfo import make_conninfo

    name = f"chat_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def open_store(dsn: str, tenant: str = "org_a", **limits) -> ChatStore:
    from psycopg.rows import dict_row

    connection = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
    store = ChatStore(connection, tenant, **limits)
    store.setup()
    return store


def turn(store: ChatStore, conversation_id: str, n: int = 1, **kw) -> tuple[int, int]:
    return store.append_turn(
        conversation_id, user_text=f"question {n}", assistant_text=f"answer {n}", **kw
    )


def test_a_conversation_keeps_its_turns_in_order_with_their_metadata(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    assert (c.title, c.message_count) == ("", 0)

    assert turn(
        store, c.id, 1, assistant_metadata={"model": "m1", "trace_id": "tr-1", "total_tokens": 9}
    ) == (1, 2)
    assert turn(store, c.id, 2) == (3, 4)

    messages = store.messages(c.id)
    assert [(m.seq, m.role, m.content) for m in messages] == [
        (1, "user", "question 1"), (2, "assistant", "answer 1"),
        (3, "user", "question 2"), (4, "assistant", "answer 2"),
    ]  # fmt: skip
    assert messages[1].metadata == {"model": "m1", "trace_id": "tr-1", "total_tokens": 9}
    after = store.get_conversation(c.id)
    assert after.message_count == 4 and after.title == "question 1", (
        "titled from the first question"
    )
    assert after.updated_at > c.updated_at
    assert store.recent_turns(c.id, 2) == [
        {"role": "user", "content": "question 2"},
        {"role": "assistant", "content": "answer 2"},
    ]


def test_messages_are_paged_from_the_newest_end(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    for n in range(1, 6):
        turn(store, c.id, n)
    newest = store.messages(c.id, limit=4)
    assert [m.seq for m in newest] == [7, 8, 9, 10]
    older = store.messages(c.id, limit=4, before_seq=newest[0].seq)
    assert [m.seq for m in older] == [3, 4, 5, 6]


def test_concurrent_turns_on_one_conversation_get_consecutive_numbers_and_never_exceed_the_cap(
    dsn,
) -> None:
    setup = open_store(dsn, max_messages=12)
    c = setup.create_conversation("alice")
    stores = [open_store(dsn, max_messages=12) for _ in range(10)]
    barrier = threading.Barrier(len(stores))
    done: list[tuple[int, int]] = []
    full: list[str] = []

    def go(i: int, s: ChatStore) -> None:
        barrier.wait()
        try:
            done.append(turn(s, c.id, i))
        except ConversationFull:
            full.append("full")

    threads = [threading.Thread(target=go, args=(i, s)) for i, s in enumerate(stores)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert len(done) == 6 and len(full) == 4, "twelve messages fit exactly six turns"
    assert sorted(seq for pair in done for seq in pair) == list(range(1, 13))
    for first, second in done:
        assert second == first + 1, "a question and its answer are never separated"
    assert [m.seq for m in setup.messages(c.id)] == list(range(1, 13))
    assert setup.get_conversation(c.id).message_count == 12


def test_a_turn_that_would_pass_the_cap_is_refused_and_nothing_is_stored(dsn) -> None:
    store = open_store(dsn, max_messages=4)
    c = store.create_conversation("alice")
    turn(store, c.id, 1)
    turn(store, c.id, 2)
    with pytest.raises(ConversationFull):
        turn(store, c.id, 3)
    assert store.get_conversation(c.id).message_count == 4 and len(store.messages(c.id)) == 4


def test_an_over_long_message_is_cut_and_marked(dsn) -> None:
    store = open_store(dsn, max_message_chars=100)
    c = store.create_conversation("alice")
    store.append_turn(c.id, user_text="q" * 500, assistant_text="short")
    user, assistant = store.messages(c.id)
    assert (
        len(user.content) == 100
        and user.content.endswith("…")
        and user.metadata["truncated"] is True
    )
    assert assistant.content == "short" and "truncated" not in assistant.metadata


def test_listing_shows_only_the_owners_conversations_newest_first_and_pages(dsn) -> None:
    store = open_store(dsn)
    mine = [store.create_conversation("alice", f"chat {i}") for i in range(5)]
    store.create_conversation("bob", "bob's")
    for c in mine[:2]:  # touching an older one moves it to the top
        turn(store, c.id)

    first = store.list_conversations("alice", limit=3)
    assert [c.id for c in first][:2] == [mine[1].id, mine[0].id]
    assert all(c.owner_id == "alice" for c in first)
    rest = store.list_conversations("alice", limit=10, before=first[-1].updated_at)
    assert {c.id for c in first} | {c.id for c in rest} == {c.id for c in mine}
    assert not ({c.id for c in first} & {c.id for c in rest})


def test_another_organization_cannot_see_or_touch_a_conversation(dsn) -> None:
    a, b = open_store(dsn, "org_a"), open_store(dsn, "org_b")
    c = a.create_conversation("alice", "secret plans")
    turn(a, c.id)

    with pytest.raises(KeyError):
        b.get_conversation(c.id)
    assert b.messages(c.id) == [] and b.list_conversations("alice") == []
    with pytest.raises(KeyError):
        turn(b, c.id)
    with pytest.raises(KeyError):
        b.rename(c.id, "mine now")
    assert b.delete(c.id) is False
    assert a.get_conversation(c.id).title == "secret plans" and len(a.messages(c.id)) == 2


def test_rename_and_delete(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    assert store.rename(c.id, "  Refund policy \n questions ").title == "Refund policy questions"
    turn(store, c.id)
    assert store.delete(c.id) is True and store.delete(c.id) is False
    with pytest.raises(KeyError):
        store.get_conversation(c.id)
    n = store.connection.execute(
        "SELECT count(*) AS n FROM chat_messages WHERE conversation_id = %s", (c.id,)
    ).fetchone()["n"]
    assert n == 0, "the messages go with the conversation"


def test_a_user_can_erase_all_of_their_own_and_only_their_own(dsn) -> None:
    store = open_store(dsn)
    for _ in range(3):
        turn(store, store.create_conversation("alice").id)
    keep = store.create_conversation("bob")
    turn(store, keep.id)

    assert store.erase_owned_by("alice") == 3

    assert store.list_conversations("alice") == []
    assert [c.id for c in store.list_conversations("bob")] == [keep.id] and len(
        store.messages(keep.id)
    ) == 2


def test_retention_removes_idle_conversations_a_batch_at_a_time(dsn) -> None:
    store = open_store(dsn)
    old, fresh = (
        store.create_conversation("alice", "old"),
        store.create_conversation("alice", "fresh"),
    )
    turn(store, old.id)
    long_ago = datetime.now(UTC) - timedelta(days=120)
    store.connection.execute(
        "UPDATE chat_conversations SET updated_at = %s WHERE id = %s", (long_ago, old.id)
    )

    assert store.purge_expired(0) == 0, "0 days means keep for ever"
    assert store.purge_expired(90) == 1

    assert [c.id for c in store.list_conversations("alice")] == [fresh.id]
    gone = store.connection.execute(
        "SELECT count(*) AS n FROM chat_messages WHERE conversation_id = %s", (old.id,)
    ).fetchone()["n"]
    assert gone == 0


def test_retention_never_touches_another_organization(dsn) -> None:
    a, b = open_store(dsn, "org_a"), open_store(dsn, "org_b")
    c = b.create_conversation("bob")
    b.connection.execute(
        "UPDATE chat_conversations SET updated_at = now() - interval '400 days' WHERE id = %s",
        (c.id,),
    )
    assert a.purge_expired(1) == 0
    assert b.get_conversation(c.id).id == c.id


def test_a_read_leaves_no_transaction_open_so_other_sessions_are_never_blocked(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    store.get_conversation(c.id)
    store.messages(c.id)
    assert store.connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    with psycopg.connect(dsn, autocommit=True) as other:
        other.execute("SET lock_timeout = '2s'")
        other.execute("CREATE INDEX IF NOT EXISTS chat_probe_idx ON chat_messages (created_at)")


def test_two_replicas_starting_together_create_the_tables_once(dsn) -> None:
    errors: list[BaseException] = []
    barrier = threading.Barrier(5)

    def start() -> None:
        try:
            barrier.wait()
            open_store(dsn)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []


# ── the columns tenant-wide usage queries read ───────────────────────────────

ANSWER_META = {
    "model": "gpt-4o",
    "input_tokens": 1200,
    "output_tokens": 300,
    "total_tokens": 1500,
    "tokens_estimated": False,
    "cached": False,
    "latency_s": 2.345,
    "cost_usd": 0.006,
    "trace_id": "tr-1",
    "safety_flagged": False,
}


def usage_turn(
    store, conversation_id, *, source="chat", user="alice", role="member", meta=None, **kw
):
    return store.append_turn(
        conversation_id,
        user_text="a question",
        assistant_text="an answer",
        assistant_metadata=ANSWER_META if meta is None else meta,
        source=source,
        user_id=user,
        user_email=f"{user}@example.com",
        user_role=role,
        **kw,
    )


def message_rows(store, conversation_id):
    return store.connection.execute(
        """
        SELECT tenant_id, role, source, user_id, user_email, user_role, agent, model, input_tokens, output_tokens,
               total_tokens, tokens_estimated, cached, latency_ms, cost_usd, metadata
        FROM chat_messages WHERE conversation_id = %s ORDER BY seq
        """,
        (conversation_id,),
    ).fetchall()


def test_each_message_records_tenant_who_asked_their_role_and_which_api_it_came_through(
    dsn,
) -> None:
    store = open_store(dsn, "org_a")
    c = store.create_conversation("alice")

    usage_turn(store, c.id, source="agent", meta={**ANSWER_META, "agent": "agent"})

    question, answer = message_rows(store, c.id)
    for row in (question, answer):
        assert (row["tenant_id"], row["source"], row["user_id"], row["user_email"], row["user_role"]) == (
            "org_a", "agent", "alice", "alice@example.com", "member",
        )  # fmt: skip
    assert (question["role"], answer["role"]) == ("user", "assistant"), (
        "the message role is a different thing"
    )
    assert (
        question["model"] is None
        and question["total_tokens"] is None
        and question["cost_usd"] is None
    )
    assert answer["agent"] == "agent"


def test_the_answer_row_has_the_measures_as_typed_columns_and_the_whole_detail_in_json(dsn) -> None:
    from decimal import Decimal

    store = open_store(dsn)
    c = store.create_conversation("alice")
    usage_turn(store, c.id)

    _, answer = message_rows(store, c.id)

    assert (answer["model"], answer["input_tokens"], answer["output_tokens"], answer["total_tokens"]) == (
        "gpt-4o", 1200, 300, 1500,
    )  # fmt: skip
    assert (answer["tokens_estimated"], answer["cached"], answer["latency_ms"]) == (
        False,
        False,
        2345,
    )
    assert answer["cost_usd"] == Decimal("0.00600000"), "an exact decimal, not a float"
    assert answer["metadata"]["trace_id"] == "tr-1", "what is not aggregated stays in the JSON"


def test_an_unpriced_answer_keeps_a_null_cost_and_a_priced_free_one_keeps_zero(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    unpriced = {k: v for k, v in ANSWER_META.items() if k != "cost_usd"}
    usage_turn(store, c.id, meta=unpriced)
    usage_turn(store, c.id, meta={**ANSWER_META, "cost_usd": 0.0})

    costs = [r["cost_usd"] for r in message_rows(store, c.id) if r["role"] == "assistant"]

    assert costs[0] is None and costs[1] == 0


def test_a_conversation_keeps_the_source_of_its_first_turn_while_each_message_keeps_its_own(
    dsn,
) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    assert store.get_conversation(c.id).origin is None

    usage_turn(store, c.id, source="chat")
    usage_turn(store, c.id, source="agent")

    assert store.get_conversation(c.id).origin == "chat"
    assert [m.source for m in store.messages(c.id)] == ["chat", "chat", "agent", "agent"]


def test_the_database_itself_refuses_an_unknown_source(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    with pytest.raises(ValueError):
        usage_turn(store, c.id, source="telepathy")
    with pytest.raises(psycopg.errors.CheckViolation):
        store.connection.execute(
            "INSERT INTO chat_messages (tenant_id, conversation_id, seq, role, content, source) "
            "VALUES ('org_a', %s, 99, 'user', 'x', 'telepathy')",
            (c.id,),
        )


USAGE_BY_SOURCE = """
    SELECT source, count(*) FILTER (WHERE role = 'assistant') AS answers,
           sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
           sum(cost_usd) AS cost_usd, round(avg(latency_ms)) AS avg_latency_ms
    FROM chat_messages WHERE tenant_id = %s AND created_at >= now() - interval '1 day'
    GROUP BY source ORDER BY source
"""


def test_the_tenant_wide_usage_query_by_source_model_and_user_reads_only_columns(dsn) -> None:
    from decimal import Decimal

    a, b = open_store(dsn, "org_a"), open_store(dsn, "org_b")
    ca, cb = a.create_conversation("alice"), b.create_conversation("zoe")
    usage_turn(a, ca.id, source="chat", user="alice")
    usage_turn(
        a,
        ca.id,
        source="chat",
        user="alice",
        meta={**ANSWER_META, "model": "qwen2.5:7b", "cost_usd": 0.0},
    )
    usage_turn(a, ca.id, source="agent", user="bob", role="admin", meta={**ANSWER_META, "input_tokens": 100,
               "output_tokens": 50, "total_tokens": 150, "cost_usd": 0.001, "latency_s": 4.0})  # fmt: skip
    usage_turn(b, cb.id, source="chat", user="zoe")  # another organization: must never be counted

    rows = a.connection.execute(USAGE_BY_SOURCE, ("org_a",)).fetchall()

    assert [(r["source"], r["answers"]) for r in rows] == [("agent", 1), ("chat", 2)]
    agent, chat = rows
    assert (agent["input_tokens"], agent["output_tokens"], agent["cost_usd"]) == (
        100,
        50,
        Decimal("0.001"),
    )
    assert chat["input_tokens"] == 2400 and chat["cost_usd"] == Decimal("0.006")

    by_model = a.connection.execute(
        "SELECT model, sum(total_tokens) AS t FROM chat_messages WHERE tenant_id = %s AND role = 'assistant' "
        "GROUP BY model ORDER BY model",
        ("org_a",),
    ).fetchall()
    assert [(r["model"], int(r["t"])) for r in by_model] == [("gpt-4o", 1650), ("qwen2.5:7b", 1500)]
    by_user = a.connection.execute(
        "SELECT user_id, user_role, count(*) AS n FROM chat_messages WHERE tenant_id = %s AND role = 'user' "
        "GROUP BY user_id, user_role ORDER BY user_id",
        ("org_a",),
    ).fetchall()
    assert [(r["user_id"], r["user_role"], r["n"]) for r in by_user] == [
        ("alice", "member", 2),
        ("bob", "admin", 1),
    ]
    unpriced = a.connection.execute(
        "SELECT count(*) AS n FROM chat_messages WHERE tenant_id = %s AND role = 'assistant' "
        "AND total_tokens > 0 AND cost_usd IS NULL",
        ("org_a",),
    ).fetchone()
    assert unpriced["n"] == 0, "the query that finds usage nobody put a price on"


OLD_SHAPE = """
CREATE TABLE chat_conversations (
    tenant_id TEXT NOT NULL, id TEXT NOT NULL, owner_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
    message_count INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (tenant_id, id));
CREATE TABLE chat_messages (
    tenant_id TEXT NOT NULL, conversation_id TEXT NOT NULL, seq INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')), content TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, conversation_id, seq),
    FOREIGN KEY (tenant_id, conversation_id) REFERENCES chat_conversations (tenant_id, id) ON DELETE CASCADE);
"""


def test_tables_made_before_these_columns_are_upgraded_in_place_without_losing_a_message(
    dsn,
) -> None:
    with psycopg.connect(dsn, autocommit=True) as raw:
        raw.execute(OLD_SHAPE)
        raw.execute(
            "INSERT INTO chat_conversations (tenant_id, id, owner_id, title, message_count) VALUES ('org_a', 'old', 'alice', 'Old chat', 2)"
        )
        raw.execute(
            "INSERT INTO chat_conversations (tenant_id, id, owner_id) VALUES ('org_a', 'empty', 'alice')"
        )
        raw.execute(
            "INSERT INTO chat_messages (tenant_id, conversation_id, seq, role, content, metadata) VALUES ('org_a', 'old', 1, 'user', 'q', '{}'), ('org_a', 'old', 2, 'assistant', 'a', '{\"model\": \"m\"}')"
        )

    store = open_store(dsn, "org_a")  # runs the setup that adds the columns

    old = store.messages("old")
    assert [(m.content, m.source, m.agent) for m in old] == [
        ("q", "chat", None),
        ("a", "chat", None),
    ]
    assert store.get_conversation("old").origin == "chat", (
        "everything saved before came through /chat"
    )
    assert store.get_conversation("empty").origin is None
    usage_turn(store, "old", source="agent")
    assert [m.source for m in store.messages("old")] == ["chat", "chat", "agent", "agent"]
    assert store.get_conversation("old").origin == "chat"
    open_store(dsn, "org_a")  # and setting up again changes nothing


COST_BY_STAGE = """
    SELECT call->>'stage' AS stage, call->>'model' AS model,
           count(*) AS calls,
           sum((call->>'input_tokens')::int) AS input_tokens,
           sum((call->>'output_tokens')::int) AS output_tokens,
           sum((call->>'cost_usd')::numeric) AS cost_usd
    FROM chat_messages m, jsonb_array_elements(m.metadata->'calls') AS call
    WHERE m.tenant_id = %s AND m.source = 'agent'
    GROUP BY 1, 2 ORDER BY 1, 2
"""


def test_the_per_node_breakdown_in_the_json_can_be_unpacked_and_summed_by_sql(dsn) -> None:
    from decimal import Decimal

    store = open_store(dsn)
    other = open_store(dsn, "org_b")
    c, c2 = store.create_conversation("alice"), other.create_conversation("zoe")
    calls = [
        {
            "stage": "model-routing",
            "model": "qwen2.5:7b",
            "input_tokens": 40,
            "output_tokens": 10,
            "cost_usd": 0.0,
        },
        {
            "stage": "answer",
            "model": "gpt-4o",
            "input_tokens": 1000,
            "output_tokens": 200,
            "cost_usd": 0.0045,
        },
    ]
    for _ in range(2):  # two agent turns with the same shape
        usage_turn(
            store,
            c.id,
            source="agent",
            meta={**ANSWER_META, "agent": "agent", "cost_usd": 0.0045, "calls": calls},
        )
    usage_turn(
        other, c2.id, source="agent", meta={**ANSWER_META, "calls": calls}
    )  # another organization

    rows = store.connection.execute(COST_BY_STAGE, ("org_a",)).fetchall()

    assert [(r["stage"], r["model"], r["calls"]) for r in rows] == [
        ("answer", "gpt-4o", 2),
        ("model-routing", "qwen2.5:7b", 2),
    ]
    answer, routing = rows
    assert (answer["input_tokens"], answer["output_tokens"], answer["cost_usd"]) == (
        2000,
        400,
        Decimal("0.009"),
    )
    assert routing["cost_usd"] == 0
    # The typed totals and the per-call detail describe the same spend.
    total = store.connection.execute(
        "SELECT sum(cost_usd) AS c FROM chat_messages WHERE tenant_id = 'org_a' AND role = 'assistant'"
    ).fetchone()["c"]
    assert total == sum(r["cost_usd"] for r in rows)


def test_a_generated_title_only_replaces_the_title_the_conversation_started_with(dsn) -> None:
    store = open_store(dsn)
    created = store.create_conversation("alice", "what is the capital of india")
    before = store.get_conversation(created.id).updated_at
    assert store.set_generated_title(
        created.id, "Capital of India", replacing="what is the capital of india"
    )
    assert store.get_conversation(created.id).title == "Capital of India"
    assert (
        store.get_conversation(created.id).updated_at == before
    )  # a new title is not new activity
    # Written once: the title it started with is gone, so a second attempt (or a rename in between) loses.
    assert not store.set_generated_title(
        created.id, "Something else", replacing="what is the capital of india"
    )
    renamed = store.create_conversation("alice", "first words")
    store.rename(renamed.id, "My own name")
    assert not store.set_generated_title(renamed.id, "Model title", replacing="first words")
    assert store.get_conversation(renamed.id).title == "My own name"
    other = open_store(dsn, tenant="org_b")
    assert not other.set_generated_title(created.id, "Cross-tenant", replacing="Capital of India")


def test_a_conversation_gets_the_id_the_caller_chose_and_otherwise_makes_one(dsn) -> None:
    store = open_store(dsn)
    chosen = "ab" * 16

    made = store.create_conversation("alice", conversation_id=chosen)
    other = store.create_conversation("alice")

    assert made.id == chosen and store.get_conversation(chosen).owner_id == "alice"
    assert len(other.id) == 32 and other.id != chosen


# ── bookmarks ────────────────────────────────────────────────────────────────


def test_a_bookmark_marks_a_question_and_marking_it_again_changes_nothing(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    turn(store, c.id, 1)
    turn(store, c.id, 2)  # questions at 1 and 3, answers at 2 and 4

    first = store.add_bookmark(c.id, 3, "alice")
    again = store.add_bookmark(c.id, 3, "alice")

    assert (first.seq, first.content) == (3, "question 2") and again.created_at == first.created_at
    assert [b.seq for b in store.bookmarks(c.id, "alice")] == [3]


def test_only_a_question_can_be_bookmarked(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    turn(store, c.id, 1)

    for seq in (2, 99):  # an answer; a message that does not exist
        with pytest.raises(KeyError):
            store.add_bookmark(c.id, seq, "alice")
    assert store.bookmarks(c.id, "alice") == []


def test_each_person_has_their_own_bookmarks_in_one_conversation(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    turn(store, c.id, 1)
    turn(store, c.id, 2)

    store.add_bookmark(c.id, 1, "alice")
    store.add_bookmark(c.id, 3, "bob")

    assert [b.seq for b in store.bookmarks(c.id, "alice")] == [1]
    assert [b.seq for b in store.bookmarks(c.id, "bob")] == [3]
    assert store.remove_bookmark(c.id, 1, "bob") is False  # not theirs to remove
    assert store.remove_bookmark(c.id, 1, "alice") is True
    assert store.remove_bookmark(c.id, 1, "alice") is False
    assert store.bookmarks(c.id, "alice") == []


def test_bookmarks_come_in_the_order_the_questions_were_asked(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    for n in range(1, 4):
        turn(store, c.id, n)

    for seq in (5, 1, 3):
        store.add_bookmark(c.id, seq, "alice")

    assert [b.seq for b in store.bookmarks(c.id, "alice")] == [1, 3, 5]


def test_a_person_can_hold_only_so_many_bookmarks_in_a_conversation_and_the_extra_one_leaves_no_trace(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    for n in range(1, MAX_BOOKMARKS + 2):
        turn(store, c.id, n)
    for n in range(MAX_BOOKMARKS):
        store.add_bookmark(c.id, 2 * n + 1, "alice")

    with pytest.raises(BookmarkLimit):
        store.add_bookmark(c.id, 2 * MAX_BOOKMARKS + 1, "alice")

    assert len(store.bookmarks(c.id, "alice")) == MAX_BOOKMARKS  # rolled back, not half added
    store.add_bookmark(c.id, 1, "alice")  # one already held is still fine
    store.add_bookmark(c.id, 1, "bob")  # and the limit is per person


def test_bookmarks_go_with_the_conversation(dsn) -> None:
    store = open_store(dsn)
    c = store.create_conversation("alice")
    turn(store, c.id, 1)
    store.add_bookmark(c.id, 1, "alice")

    assert store.delete(c.id)

    with store.connection.transaction():
        left = store.connection.execute("SELECT count(*) AS n FROM chat_bookmarks").fetchone()
    assert left["n"] == 0  # the foreign key cascades from the message, which cascades from the conversation


def test_bookmarks_of_one_organization_are_not_seen_by_another(dsn) -> None:
    store = open_store(dsn, tenant="org_a")
    c = store.create_conversation("alice")
    turn(store, c.id, 1)
    store.add_bookmark(c.id, 1, "alice")
    other = open_store(dsn, tenant="org_b")

    assert other.bookmarks(c.id, "alice") == []
    with pytest.raises(KeyError):
        other.add_bookmark(c.id, 1, "alice")


# ── conversations about documents are kept apart from chats and agent runs ───────────


def test_the_two_kinds_are_listed_apart_with_the_same_search_and_paging(dsn) -> None:
    store = open_store(dsn)
    chat = store.create_conversation("alice", "handbook chat")
    turn(store, chat.id)
    agent = store.create_conversation("alice", "handbook agent run")
    turn(store, agent.id, source="agent")
    asked = [store.create_conversation("alice", f"handbook question {n}", origin="documents") for n in range(3)]
    for conversation in asked:
        turn(store, conversation.id, source="documents")

    chats = store.list_conversations("alice")
    about_documents = store.list_conversations("alice", documents=True)

    assert {c.id for c in chats} == {chat.id, agent.id}
    assert [c.id for c in about_documents] == [c.id for c in reversed(asked)]
    assert {c.origin for c in about_documents} == {"documents"}
    first = store.list_conversations("alice", documents=True, limit=2, query="HANDBOOK")
    rest = store.list_conversations(
        "alice", documents=True, query="handbook", before=first[-1].updated_at, before_id=first[-1].id
    )
    assert len(first) == 2 and [c.id for c in first + rest] == [c.id for c in reversed(asked)]
    assert store.list_conversations("bob", documents=True) == []


def test_a_conversation_born_as_documents_is_never_listed_as_a_chat_even_before_its_first_turn(dsn) -> None:
    store = open_store(dsn)
    born = store.create_conversation("alice", "q", origin="documents")  # the first turn failed to save

    assert born.origin == "documents" and born.message_count == 0
    assert store.list_conversations("alice") == []
    assert [c.id for c in store.list_conversations("alice", documents=True)] == [born.id]
    untyped = store.create_conversation("alice", "untyped")  # no turn yet, no kind: an ordinary one
    assert [c.id for c in store.list_conversations("alice")] == [untyped.id]


def test_an_unknown_kind_is_refused_by_the_store(dsn) -> None:
    store = open_store(dsn)

    with pytest.raises(ValueError):
        store.create_conversation("alice", origin="spreadsheet")
    with pytest.raises(ValueError):
        turn(store, store.create_conversation("alice").id, source="spreadsheet")


def test_a_database_made_before_documents_conversations_accepts_them_once_set_up_again(dsn) -> None:
    store = open_store(dsn)
    old_checks = (
        ("chat_conversations", "chat_conversations_origin_check", "origin"),
        ("chat_messages", "chat_messages_source_check", "source"),
    )
    for table, name, column in old_checks:  # what a database created before this change has
        store.connection.execute(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
        store.connection.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({column} IN ('chat', 'agent'))"
        )
    c = store.create_conversation("alice")
    with pytest.raises(psycopg.errors.CheckViolation):
        turn(store, c.id, source="documents")
    turn(store, c.id)  # a chat still saves

    upgraded = open_store(dsn)  # the API starting up runs setup() again

    turn(upgraded, c.id, 2, source="documents")
    assert [m.source for m in upgraded.messages(c.id)] == ["chat", "chat", "documents", "documents"]
    again = open_store(dsn)  # and setting up once more changes nothing
    definitions = [
        row["definition"]
        for row in again.connection.execute(
            "SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint "
            "WHERE conname IN ('chat_conversations_origin_check', 'chat_messages_source_check')"
        ).fetchall()
    ]
    assert len(definitions) == 2 and all("documents" in d for d in definitions)
    with pytest.raises(psycopg.errors.CheckViolation):  # the widened check still refuses a kind nobody defined
        again.connection.execute("UPDATE chat_conversations SET origin = 'spreadsheet' WHERE id = %s", (c.id,))
