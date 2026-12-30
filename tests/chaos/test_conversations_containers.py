"""Saved conversations on real containers: both API replicas, the real PostgreSQL and MLflow; only the model is fake.

What the unit and PostgreSQL tests cannot show: that the API's own start-up creates the tables on a fresh database
with two replicas starting together, that a conversation begun on one replica continues on the other (the server,
not a replica or the browser, holds it), that it survives restarting the API, and that who may see it holds when
the requests arrive at the real application.

The requests are made *inside the API containers* against the real application, supplying only who is asking
(the document routes and these accept a verified WorkOS organization, and the stand-in stack has no WorkOS) and a
canned model that reports how many messages it was sent.
"""

from __future__ import annotations

import base64
import contextlib
import json
import threading
from types import SimpleNamespace

import psycopg
import pytest

pytestmark = pytest.mark.chaos

TENANT = "org_01CHAOSCHAT"

_IN_CONTAINER = r"""
import base64, json, sys
from types import SimpleNamespace
from fastapi.testclient import TestClient
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency, cache_dependency, llm_client_dependency, tenant_id_dependency,
)
from ai_engineer_lab.api.main import app

request = json.loads(base64.b64decode(sys.argv[1]))


class Completions:
    def create(self, **kwargs):
        usage = SimpleNamespace(total_tokens=10, prompt_tokens=6, completion_tokens=4)
        text = f"I saw {len(kwargs['messages'])} messages."
        return iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))], usage=None),
            SimpleNamespace(choices=[], usage=usage),
        ])


# The agents and the model router reach the model through their own client: fake that one too. It answers
# according to what it is shown, so a test can tell whether the earlier turns reached the agent.
import ai_engineer_lab.graphs.agent as agent_module
import ai_engineer_lab.graphs.model_routing as model_routing
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.pricing import ModelPrice


class AgentCompletions:
    def create(self, **kwargs):
        messages = kwargs["messages"]
        prompt = messages[-1]["content"]
        if messages[0]["role"] == "system" and "Classify the user" in messages[0]["content"]:
            text = '{"task_type": "general", "reason": "test"}'
        elif "Earlier in this conversation" in prompt:
            text = "I was shown earlier turns."
        else:
            text = "I was shown nothing earlier."
        usage = SimpleNamespace(prompt_tokens=len(prompt) // 4 + 10, completion_tokens=5, total_tokens=len(prompt) // 4 + 15)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], usage=usage)


fake_agent_client = SimpleNamespace(chat=SimpleNamespace(completions=AgentCompletions()))
agent_module.get_llm_client = lambda *a, **k: fake_agent_client
model_routing.get_llm_client = lambda *a, **k: fake_agent_client
settings = get_settings()
for name in {settings.llm_model, settings.llm_router_model or settings.llm_model}:
    settings.llm_pricing[name] = ModelPrice(input_per_1k=0.002, output_per_1k=0.004)

user = AuthenticatedUser(
    request["user"][0], request["tenant"], request["user"][1], email=f"{request['user'][0]}@example.com"
)
app.dependency_overrides[current_user] = lambda: user
app.dependency_overrides[tenant_id_dependency] = lambda: request["tenant"]
app.dependency_overrides[llm_client_dependency] = lambda: SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
app.dependency_overrides[budget_tracker_dependency] = lambda: None
app.dependency_overrides[cache_dependency] = lambda: None
response = TestClient(app, raise_server_exceptions=False).request(
    request["method"], request["path"], json=request.get("json"), params=request.get("params")
)
print("@@RESULT@@" + json.dumps({"status": response.status_code, "body": base64.b64encode(response.content).decode()}))
"""


def call(
    stack, service, method, path, *, body=None, params=None, user=("alice", "member"), tenant=TENANT
) -> SimpleNamespace:
    request = {
        "method": method,
        "path": path,
        "json": body,
        "params": params,
        "tenant": tenant,
        "user": list(user),
    }
    encoded = base64.b64encode(json.dumps(request).encode()).decode()
    run = stack.compose(
        "exec", "-T", service, "python", "-c", _IN_CONTAINER, encoded, check=False, timeout=180
    )
    marker = [line for line in run.stdout.splitlines() if line.startswith("@@RESULT@@")]
    assert marker, f"in-container request failed:\n{run.stdout[-1500:]}\n{run.stderr[-1500:]}"
    result = json.loads(marker[-1][len("@@RESULT@@") :])
    content = base64.b64decode(result["body"])
    text = content.decode(errors="replace")
    return SimpleNamespace(
        status_code=result["status"],
        text=text,
        json=lambda: json.loads(content),
        events=_events(text) if result["status"] == 200 and "event:" in text else [],
    )


def _events(text: str) -> list[tuple[str, dict]]:
    """The server-sent events of a /chat response as (name, data)."""
    events, name = [], None
    for line in text.splitlines():
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and name:
            with contextlib.suppress(json.JSONDecodeError):
                events.append((name, json.loads(line.split(":", 1)[1])))
    return events


def chat(stack, service, question, **extra) -> dict:
    user = extra.pop("user", ("alice", "member"))
    reply = call(stack, service, "POST", "/chat", body={"question": question, **extra}, user=user)
    assert reply.status_code == 200, reply.text
    return {name: data for name, data in reply.events} | {
        "answer": "".join(d.get("content", "") for n, d in reply.events if n == "token"),
        "names": [n for n, _ in reply.events],
    }


def rows(stack, query: str, *args):
    with psycopg.connect(stack.dsn) as conn:
        return conn.execute(query, args or None).fetchall()


def rows_as_dicts(stack, query: str, *args):
    from psycopg.rows import dict_row

    with psycopg.connect(stack.dsn, row_factory=dict_row) as conn:
        return conn.execute(query, args or None).fetchall()


def test_the_api_created_the_tables_itself_on_a_fresh_database(healthy) -> None:
    stack = healthy
    tables = {
        r[0] for r in rows(stack, "select tablename from pg_tables where tablename like 'chat_%'")
    }
    assert tables == {"chat_conversations", "chat_messages"}


def test_a_conversation_begun_on_one_replica_continues_on_the_other(healthy) -> None:
    stack = healthy
    first = chat(stack, "api", "How many days for a refund?", save_history=True)
    assert first["names"][-1] == "done" and first["done"]["history_saved"] is True
    assert first["answer"] == "I saw 1 messages."
    conversation_id = first["done"]["conversation_id"]

    second = chat(stack, "api-2", "And for hostels?", conversation_id=conversation_id)

    assert second["answer"] == "I saw 3 messages.", (
        "the other replica loaded the first turn from the database"
    )
    assert (
        second["done"]["message_seq"] == 4 and second["done"]["conversation_id"] == conversation_id
    )
    detail = call(stack, "api", "GET", f"/conversations/{conversation_id}").json()
    assert [(m["seq"], m["role"]) for m in detail["messages"]] == [
        (1, "user"), (2, "assistant"), (3, "user"), (4, "assistant"),
    ]  # fmt: skip
    assert detail["conversation"]["title"] == "How many days for a refund?"
    assert detail["messages"][1]["metadata"]["model"], "each answer records how it was made"
    assert detail["messages"][1]["metadata"].get("trace_id"), "and links to its MLflow trace"


def test_a_conversation_survives_restarting_both_replicas(healthy) -> None:
    stack = healthy
    conversation_id = chat(stack, "api", "Remember this.", save_history=True)["done"][
        "conversation_id"
    ]

    stack.compose("restart", "api", "api-2")
    stack.wait_healthy("api", "api-2")

    detail = call(stack, "api-2", "GET", f"/conversations/{conversation_id}")
    assert detail.status_code == 200 and len(detail.json()["messages"]) == 2
    again = chat(stack, "api", "Still there?", conversation_id=conversation_id)
    assert again["answer"] == "I saw 3 messages."


def test_a_chat_that_is_not_saved_leaves_nothing_behind(healthy) -> None:
    stack = healthy
    (before,) = rows(stack, "select count(*) from chat_messages")[0:1]

    reply = chat(stack, "api", "Do not keep this.")

    assert "conversation_id" not in reply["done"] and "history_saved" not in reply["done"]
    assert rows(stack, "select count(*) from chat_messages")[0] == before


def test_nobody_else_sees_it_not_even_an_administrator_who_can_still_delete_it(healthy) -> None:
    stack = healthy
    conversation_id = chat(stack, "api", "Private question.", save_history=True)["done"][
        "conversation_id"
    ]

    for who in (("bob", "member"), ("root", "admin")):
        assert (
            call(stack, "api", "GET", f"/conversations/{conversation_id}", user=who).status_code
            == 404
        )
        refused = chat(stack, "api-2", "Let me in.", conversation_id=conversation_id, user=who)
        assert refused["names"] == ["error"] and "not found" in refused["error"]["message"]
    assert (
        len(call(stack, "api", "GET", f"/conversations/{conversation_id}").json()["messages"]) == 2
    )
    assert call(stack, "api", "GET", "/conversations", user=("bob", "member")).json() == []

    assert (
        call(
            stack, "api", "DELETE", f"/conversations/{conversation_id}", user=("root", "admin")
        ).status_code
        == 204
    )
    assert call(stack, "api", "GET", f"/conversations/{conversation_id}").status_code == 404
    assert (
        rows(
            stack, "select count(*) from chat_messages where conversation_id = %s", conversation_id
        )[0][0]
        == 0
    )


def test_six_simultaneous_turns_from_both_replicas_get_consecutive_numbers(healthy) -> None:
    stack = healthy
    conversation_id = chat(stack, "api", "Start.", save_history=True)["done"]["conversation_id"]
    results: list[dict] = []
    errors: list[BaseException] = []

    def send(i: int) -> None:
        try:
            results.append(
                chat(stack, ("api", "api-2")[i % 2], f"turn {i}", conversation_id=conversation_id)
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=send, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(240)

    assert errors == [] and all(r["done"]["history_saved"] for r in results)
    stored = call(
        stack, "api", "GET", f"/conversations/{conversation_id}", params={"limit": 100}
    ).json()
    assert [m["seq"] for m in stored["messages"]] == list(range(1, 15))
    assert [m["role"] for m in stored["messages"]] == ["user", "assistant"] * 7, (
        "a question and its answer stay together"
    )


def test_the_list_is_the_callers_own_and_deleting_all_of_them_touches_only_those(healthy) -> None:
    stack = healthy
    mine = [
        chat(stack, "api", f"mine {i}", save_history=True)["done"]["conversation_id"]
        for i in range(2)
    ]
    theirs = chat(stack, "api-2", "theirs", save_history=True, user=("carol", "member"))["done"][
        "conversation_id"
    ]

    listed = call(stack, "api", "GET", "/conversations", params={"limit": 200}).json()
    assert set(mine) <= {c["id"] for c in listed} and theirs not in {c["id"] for c in listed}

    erased = call(stack, "api", "DELETE", "/conversations")
    assert erased.status_code == 200 and erased.json()["deleted"] >= 2
    assert call(stack, "api", "GET", "/conversations").json() == []
    assert (
        call(stack, "api", "GET", "/conversations", user=("carol", "member")).json()[0]["id"]
        == theirs
    )


# ── the agent ────────────────────────────────────────────────────────────────


def agent(stack, service, question, **extra) -> dict:
    user = extra.pop("user", ("alice", "member"))
    tenant = extra.pop("tenant", TENANT)
    reply = call(
        stack,
        service,
        "POST",
        "/chat/agent",
        body={"question": question, **extra},
        user=user,
        tenant=tenant,
    )
    return {"status": reply.status_code, **(reply.json() if reply.text.startswith("{") else {})}


def test_an_agent_turn_is_saved_and_a_chat_turn_on_the_other_replica_continues_it(healthy) -> None:
    stack = healthy
    first = agent(stack, "api", "And after the revision?", save_history=True)
    assert first["status"] == 200 and first["history_saved"] is True and first["message_seq"] == 2
    assert first["final_answer"] == "I was shown nothing earlier."
    conversation_id = first["conversation_id"]

    second = chat(stack, "api-2", "Thanks, and one more thing.", conversation_id=conversation_id)

    assert second["answer"] == "I saw 3 messages.", (
        "the plain chat on the other replica saw the agent's turn"
    )
    detail = call(stack, "api", "GET", f"/conversations/{conversation_id}").json()
    assert detail["conversation"]["origin"] == "agent"
    assert [(m["source"], m["role"]) for m in detail["messages"]] == [
        ("agent", "user"), ("agent", "assistant"), ("chat", "user"), ("chat", "assistant"),
    ]  # fmt: skip
    assert detail["messages"][1]["agent"] == "agent" and detail["messages"][1]["metadata"]["trace"]


def test_the_agent_is_shown_the_earlier_turns_of_the_conversation_it_joins(healthy) -> None:
    stack = healthy
    conversation_id = chat(stack, "api", "How many days for a refund?", save_history=True)["done"][
        "conversation_id"
    ]

    joined = agent(stack, "api-2", "And after the revision?", conversation_id=conversation_id)

    assert joined["status"] == 200 and joined["final_answer"] == "I was shown earlier turns."
    assert joined["message_seq"] == 4


def test_every_saved_turn_has_the_columns_a_tenant_wide_usage_query_reads(healthy) -> None:
    stack = healthy
    tenant = "org_01CHAOSUSAGE"
    chat(
        stack, "api", "q one", save_history=True, user=("alice", "member")
    )  # a plain chat, in the other tenant
    a = agent(stack, "api", "q two", save_history=True, user=("bob", "admin"), tenant=tenant)
    assert a["status"] == 200

    rows = rows_as_dicts(
        stack,
        """
        SELECT role, source, user_id, user_email, user_role, agent, model, input_tokens, output_tokens,
               total_tokens, tokens_estimated, cached, latency_ms, cost_usd, metadata
        FROM chat_messages WHERE tenant_id = %s ORDER BY seq
        """,
        tenant,
    )
    question, answer = rows
    assert (question["source"], question["user_id"], question["user_role"]) == (
        "agent",
        "bob",
        "admin",
    )
    assert question["user_email"] == "bob@example.com" and answer["user_email"] == "bob@example.com"
    assert (answer["role"], answer["agent"], answer["tokens_estimated"], answer["cached"]) == (
        "assistant", "agent", False, False,
    )  # fmt: skip
    assert answer["input_tokens"] > 0 and answer["output_tokens"] > 0 and answer["latency_ms"] >= 0
    expected = round(
        answer["input_tokens"] / 1000 * 0.002 + answer["output_tokens"] / 1000 * 0.004, 8
    )
    assert float(answer["cost_usd"]) == pytest.approx(expected, abs=1e-8), (
        "priced per call from the stored tokens"
    )
    # The same spend, node by node, in the JSON: the classifier call and the answering call, each with its own tokens.
    calls = answer["metadata"]["calls"]
    assert [c["stage"] for c in calls] == ["model-routing", "answer"]
    assert sum(c["input_tokens"] for c in calls) == answer["input_tokens"]
    assert sum(c["output_tokens"] for c in calls) == answer["output_tokens"]
    assert sum(c["cost_usd"] for c in calls) == pytest.approx(float(answer["cost_usd"]), abs=1e-7)
    by_source = rows_as_dicts(
        stack,
        "SELECT source, count(*) FILTER (WHERE role = 'assistant') AS answers, sum(total_tokens) AS tokens "
        "FROM chat_messages WHERE tenant_id = %s GROUP BY source",
        tenant,
    )
    assert [(r["source"], r["answers"]) for r in by_source] == [("agent", 1)]


def test_nobody_else_can_make_an_agent_continue_their_conversation(healthy) -> None:
    stack = healthy
    conversation_id = agent(stack, "api", "private", save_history=True)["conversation_id"]

    for who in (("bob", "member"), ("root", "admin")):
        refused = agent(stack, "api-2", "let me in", conversation_id=conversation_id, user=who)
        assert refused["status"] == 404
    assert (
        len(call(stack, "api", "GET", f"/conversations/{conversation_id}").json()["messages"]) == 2
    )
