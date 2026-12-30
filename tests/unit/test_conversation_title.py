"""Model-written conversation titles (docs/chat_history.md): what is accepted as a title, that a failure never
surfaces, and that a new conversation (and only a new one) is titled, never over a person's own rename."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import ai_engineer_lab.api.chat_history as chat_history
import pytest
from chat_fakes import FakeStore

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.clients.conversation_title import clean_title, generate_title
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

ALICE = AuthenticatedUser("alice", "org_01ABC", "member")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Capital of India", "Capital of India"),
        ('"Python addition function."', "Python addition function"),
        ("Title: MLflow overview", "MLflow overview"),
        ("**Refund window policy**", "Refund window policy"),
        ("  \n\nplanning a trip to Japan!\nextra line ignored", "Planning a trip to Japan"),
        ("`Debugging a FastAPI route`", "Debugging a FastAPI route"),
        ("¿Cómo funciona MLflow?", "¿Cómo funciona MLflow"),
    ],
)
def test_a_reply_is_cleaned_into_a_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        '""',
        "I'm sorry, but I can't help with that request because it is against my policy.",
        "x" * 80,
    ],
)
def test_an_unusable_reply_gives_no_title(raw) -> None:
    assert clean_title(raw) is None


class Client:
    def __init__(self, reply: str | Exception) -> None:
        self.reply, self.seen = reply, None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.seen = kwargs
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply))]
        )


def test_the_model_is_asked_in_the_users_own_words_with_a_small_budget() -> None:
    client = Client("Capital of India")
    settings = Settings(_env_file=None, chat_title_model="small-endpoint")
    assert (
        generate_title("what is the capital of india", "New Delhi.", settings, client=client)
        == "Capital of India"
    )
    assert client.seen["model"] == "small-endpoint"
    assert client.seen["max_tokens"] <= 32
    assert "same language" in client.seen["messages"][0]["content"]
    assert "capital of india" in client.seen["messages"][1]["content"]


def test_a_long_exchange_is_cut_before_it_is_sent() -> None:
    client = Client("A topic")
    generate_title("q" * 5000, "a" * 5000, Settings(_env_file=None), client=client)
    assert len(client.seen["messages"][1]["content"]) < 1500


def test_it_uses_the_default_model_when_no_title_model_is_set() -> None:
    client = Client("A topic")
    generate_title("q", "a", Settings(_env_file=None, llm_model="main"), client=client)
    assert client.seen["model"] == "main"


@pytest.mark.parametrize(
    "failure", [TimeoutError("slow"), ConnectionError("down"), RuntimeError("boom")]
)
def test_any_model_failure_is_swallowed(failure) -> None:
    assert generate_title("q", "a", Settings(_env_file=None), client=Client(failure)) is None


@pytest.fixture
def store(monkeypatch) -> FakeStore:
    fake = FakeStore()

    @contextmanager
    def open_store(tenant_id, settings=None, conn_string=None):
        yield fake

    monkeypatch.setattr(chat_history, "postgres_chat_store", open_store)
    return fake


def session(**settings) -> chat_history.ChatHistorySession:
    return chat_history.ChatHistorySession(
        Settings(_env_file=None, **settings), ALICE, conversation_id=None
    )


def test_a_new_conversation_keeps_its_first_question_as_title_and_is_queued_for_a_better_one(
    store, monkeypatch
) -> None:
    queued: list[tuple] = []
    monkeypatch.setattr(chat_history, "schedule_title", lambda *args: queued.append(args))
    saved = session().save("what is the capital of india", "New Delhi.")
    conversation = store.get_conversation(saved["conversation_id"])
    assert conversation.title == "what is the capital of india"
    assert saved["title_pending"] is True
    ((_, tenant, conversation_id, replacing, question, answer),) = queued
    assert (tenant, conversation_id, replacing) == (
        "org_01ABC",
        conversation.id,
        "what is the capital of india",
    )
    assert (question, answer) == ("what is the capital of india", "New Delhi.")


def test_a_later_turn_in_an_existing_conversation_is_not_retitled(store, monkeypatch) -> None:
    first = session().save("hello", "Hi!")
    queued: list = []
    monkeypatch.setattr(chat_history, "schedule_title", lambda *args: queued.append(args))
    again = chat_history.ChatHistorySession(
        Settings(_env_file=None), ALICE, conversation_id=first["conversation_id"]
    )
    saved = again.save("and another thing", "Sure.")
    assert queued == [] and "title_pending" not in saved


def test_titles_can_be_turned_off(store, monkeypatch) -> None:
    queued: list = []
    monkeypatch.setattr(chat_history, "schedule_title", lambda *args: queued.append(args))
    saved = session(chat_title_generation=False).save("hello", "Hi!")
    assert queued == [] and "title_pending" not in saved


def test_a_scheduling_failure_never_loses_the_saved_turn(store, monkeypatch) -> None:
    def broken(*args):
        raise RuntimeError("pool is shut down")

    monkeypatch.setattr(chat_history, "schedule_title", broken)
    saved = session().save("hello", "Hi!")
    assert saved["history_saved"] is True and "title_pending" not in saved


def run_write_title(
    store, monkeypatch, reply: str | None, *, rename_to: str | None = None, redact: bool = False
):
    settings = Settings(_env_file=None, chat_history_redact_stored=redact)
    created = store.create_conversation("alice", "hello there")
    if rename_to:
        store.set_generated_title(created.id, rename_to, replacing="hello there")
    monkeypatch.setattr(chat_history, "generate_title", lambda *args, **kwargs: reply)
    wrote = chat_history.write_title(
        settings, "org_01ABC", created.id, "hello there", "hello there", "Hi!"
    )
    return wrote, store.get_conversation(created.id).title


def test_the_title_replaces_the_first_one(store, monkeypatch) -> None:
    assert run_write_title(store, monkeypatch, "Friendly greeting") == (True, "Friendly greeting")


def test_a_person_who_renamed_it_meanwhile_keeps_their_name(store, monkeypatch) -> None:
    assert run_write_title(store, monkeypatch, "Friendly greeting", rename_to="My notes") == (
        False,
        "My notes",
    )


def test_no_title_from_the_model_changes_nothing(store, monkeypatch) -> None:
    assert run_write_title(store, monkeypatch, None) == (False, "hello there")


def test_a_title_is_redacted_when_stored_text_is(store, monkeypatch) -> None:
    wrote, title = run_write_title(
        store, monkeypatch, "Email jane.doe@example.com about invoice", redact=True
    )
    assert wrote and "jane.doe@example.com" not in title


def test_a_storage_failure_while_titling_is_swallowed(monkeypatch) -> None:
    @contextmanager
    def broken(tenant_id, settings=None, conn_string=None):
        raise RuntimeError("database down")
        yield  # pragma: no cover

    monkeypatch.setattr(chat_history, "postgres_chat_store", broken)
    monkeypatch.setattr(chat_history, "generate_title", lambda *args, **kwargs: "A title")
    assert chat_history.write_title(Settings(_env_file=None), "org", "c", "t", "q", "a") is False
