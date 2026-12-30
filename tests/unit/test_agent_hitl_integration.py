"""End-to-end integration of HITL approval with the canonical agent, supervisor, ledger, and API routes."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ai_engineer_lab.agents.catalog import AgentDefinition
from ai_engineer_lab.agents.policy import Decision
from ai_engineer_lab.agents.spec import InvalidAgentSpec, parse_spec
from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import hitl_checkpointer_dependency, hitl_store_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.graphs import agent as agent_module
from ai_engineer_lab.graphs import supervisor as supervisor_module
from ai_engineer_lab.graphs.risk import assess_tool_risk, requires_approval
from ai_engineer_lab.graphs.time_travel import list_checkpoints, rewind
from ai_engineer_lab.prompts.template import PromptTemplate

pytestmark = pytest.mark.unit


# ── helpers ──────────────────────────────────────────────────────────────────


class FakeCatalog:
    def __init__(self, *agents: AgentDefinition) -> None:
        self.agents = {a.name: a for a in agents}

    def list(self, tenant_id=None):
        return sorted(self.agents.values(), key=lambda a: a.name)

    def get(self, name, tenant_id=None):
        if name not in self.agents:
            raise KeyError(name)
        return self.agents[name]

    def get_version(self, name, number, tenant_id=None):
        return self.agents[name]


class TogglePolicy:
    """Allows or denies specific tools dynamically to simulate mid-pause revocation."""

    def __init__(self, allowed_tools: set[str] | None = None) -> None:
        self.allowed_tools = allowed_tools if allowed_tools is not None else {"calculator", "lookup", "date", "web_search"}

    def authorize_agent(self, agent_name: str) -> Decision:
        return Decision(True)

    def authorize_tool(self, agent_name: str, tool_name: str) -> Decision:
        if tool_name in self.allowed_tools:
            return Decision(True)
        return Decision(False, reason="revoked")


def _agent_def(name: str, **spec) -> AgentDefinition:
    fields = {"description": f"Handles {name} questions", **spec}
    return AgentDefinition(name, 1, "Be helpful.", parse_spec(name, json.dumps(fields)))


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def _patch_agent_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    templates = {
        "agent_router": PromptTemplate("agent_router", "v1", "", "Tools:\n{{ tool_catalog }}\n{{ feedback }}\nQ: {{ user_input }}"),
        "agent_answer": PromptTemplate("agent_answer", "v1", "", "{{ feedback }}\nQ: {{ user_input }}"),
        "agent_answer_tool": PromptTemplate("agent_answer_tool", "v1", "", "{{ feedback }}\nTool: {{ tool_result }}\nQ: {{ user_input }}"),
        "agent_answer_plain": PromptTemplate("agent_answer_plain", "v1", "", "Tool: {{ tool_result }}\nQ: {{ user_input }}"),
        "agent_step": PromptTemplate("agent_step", "v1", "", "{{ instructions }}\n{{ feedback }}\n{{ observations }}\nQ: {{ user_input }}"),
        "agent_supervisor_select": PromptTemplate("agent_supervisor_select", "v1", "", "{{ agents }}\nQ: {{ user_input }}"),
    }
    monkeypatch.setattr(agent_module.registry, "get", lambda name, tenant_id=None: templates[name])
    monkeypatch.setattr(supervisor_module.registry, "get", lambda name, tenant_id=None: templates[name])


# ── risk & spec ──────────────────────────────────────────────────────────────


def test_assess_tool_risk_accounts_for_effect_and_agent_policy() -> None:
    local_safe = assess_tool_risk("calculator", "2 + 2", effect="local", approval_mode="risk")
    assert local_safe.level == "low" and not requires_approval(local_safe)

    local_risky = assess_tool_risk("lookup", "delete staging database", effect="local", approval_mode="risk")
    assert local_risky.level == "high" and requires_approval(local_risky)

    external_safe = assess_tool_risk("web_search", "python release notes", effect="external", approval_mode="risk")
    assert external_safe.level == "medium" and requires_approval(external_safe)
    assert "external_tool" in external_safe.categories

    external_high = assess_tool_risk("web_search", "delete prod billing record", effect="external", approval_mode="risk")
    assert external_high.level == "high" and "external_tool" in external_high.categories

    forced = assess_tool_risk("calculator", "2 + 2", effect="local", approval_mode="always")
    assert forced.level == "medium" and requires_approval(forced)

    disabled = assess_tool_risk("web_search", "delete prod database", effect="external", approval_mode="never")
    assert disabled.level == "low" and not requires_approval(disabled)


def test_agent_spec_validates_approval_mode() -> None:
    assert parse_spec("helper", json.dumps({"description": "Helpful test agent"})).approval_mode == "risk"
    assert parse_spec("helper", json.dumps({"description": "Helpful test agent", "approval_mode": "always"})).approval_mode == "always"
    assert parse_spec("helper", json.dumps({"description": "Helpful test agent", "approval_mode": "never"})).approval_mode == "never"
    with pytest.raises(InvalidAgentSpec, match="approval_mode"):
        parse_spec("helper", json.dumps({"description": "Helpful test agent", "approval_mode": "sometimes"}))


# ── canonical agent graph (graphs/agent.py) ──────────────────────────────────


def test_canonical_agent_auto_approves_low_risk_local_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_agent_prompts(monkeypatch)
    replies = iter([
        json.dumps({"tool": "calculator", "input": "6 * 7"}),
        json.dumps({"answer": "The answer is 42.", "confidence": "high"}),
    ])
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (next(replies), 5))
    graph = agent_module.build_graph(checkpointer=InMemorySaver(), store=InMemoryStore())

    final = graph.invoke({"user_input": "What is 6*7?", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("auto-1"))

    assert "__interrupt__" not in final
    assert final["status"] == "completed"
    assert final["approval"]["decision"] == "auto_approved"
    assert final["executed_action"] == "calculator: 6 * 7"
    assert final["final_answer"] == "The answer is 42."


def test_canonical_agent_pauses_on_external_tool_and_supports_approve_edit_reject_and_idempotency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_agent_prompts(monkeypatch)
    calls: list[str] = []

    def fake_run_tool(name: str, tool_input: str) -> str:
        calls.append(f"{name}:{tool_input}")
        return f"result for {tool_input}"

    monkeypatch.setattr(agent_module, "run_tool", fake_run_tool)

    # 1. Approve + idempotent rewind
    replies = iter([
        json.dumps({"tool": "web_search", "input": "latest python"}),
        json.dumps({"answer": "Python 3.13", "confidence": "high"}),
    ])
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (next(replies), 5))
    saver, store = InMemorySaver(), InMemoryStore()
    graph = agent_module.build_graph(checkpointer=saver, store=store)

    paused = graph.invoke({"user_input": "latest python?", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("a-approve"))
    assert calls == []
    assert paused["status"] == "awaiting_approval"
    assert paused["__interrupt__"][0].value["tool"] == "web_search"
    assert paused["__interrupt__"][0].value["workflow_kind"] == "agent"

    done = graph.invoke(Command(resume={"decision": "approve"}), config=_config("a-approve"))
    assert calls == ["web_search:latest python"]
    assert done["status"] == "completed"
    assert done["final_answer"] == "Python 3.13"

    # Rewind before execute_tool: tool must not run twice
    checkpoints = list_checkpoints(graph, "a-approve")
    before_exec = next(c for c in checkpoints if c["next"] == ("execute_tool",))
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (json.dumps({"answer": "Python 3.13", "confidence": "high"}), 5))
    replayed = rewind(graph, "a-approve", before_exec["checkpoint_id"])
    assert replayed["replayed"] is True
    assert calls == ["web_search:latest python"]

    # 2. Edit tool input
    calls.clear()
    replies = iter([
        json.dumps({"tool": "web_search", "input": "raw sensitive query"}),
        json.dumps({"answer": "Edited result", "confidence": "high"}),
    ])
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (next(replies), 5))
    graph.invoke({"user_input": "search something", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("a-edit"))
    edited = graph.invoke(
        Command(resume={"decision": "edit", "edited_action": "sanitized query"}),
        config=_config("a-edit"),
    )
    assert calls == ["web_search:sanitized query"]
    assert edited["executed_action"] == "web_search: sanitized query"

    # 3. Reject never executes tool
    calls.clear()
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (json.dumps({"tool": "web_search", "input": "danger"}), 5))
    graph.invoke({"user_input": "search danger", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("a-reject"))
    rejected = graph.invoke(
        Command(resume={"decision": "reject", "reason": "No external search"}),
        config=_config("a-reject"),
    )
    assert calls == []
    assert rejected["status"] == "rejected"
    assert rejected["final_answer"] == "Action rejected: No external search"


def test_canonical_agent_rechecks_live_policy_after_human_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_agent_prompts(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(agent_module, "run_tool", lambda name, value: calls.append(value) or "ok")
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (json.dumps({"tool": "web_search", "input": "news"}), 5))
    policy = TogglePolicy({"web_search"})
    graph = agent_module.build_graph(checkpointer=InMemorySaver(), store=InMemoryStore())

    with agent_module.use_run_policy(policy):
        paused = graph.invoke({"user_input": "news?", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("a-policy"))
    assert "__interrupt__" in paused

    # Permission revoked while waiting for human decision.
    policy.allowed_tools.clear()
    with agent_module.use_run_policy(policy):
        stopped = graph.invoke(Command(resume={"decision": "approve"}), config=_config("a-policy"))

    assert calls == []
    assert stopped["status"] == "failed"
    assert stopped["policy_denied"] is True
    assert "not permitted" in stopped["final_answer"]


# ── supervisor graph (graphs/supervisor.py) ──────────────────────────────────


def test_supervisor_pauses_on_always_mode_keeps_manifest_and_supports_edit_and_policy_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_agent_prompts(monkeypatch)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(supervisor_module, "run_tool", lambda name, value: calls.append((name, value)) or f"ran:{value}")

    catalog = FakeCatalog(_agent_def("math", tools=["calculator"], approval_mode="always"))
    replies = iter([
        json.dumps({"action": "tool", "tool": "calculator", "input": "6 * 7"}),
        json.dumps({"action": "answer", "answer": "Done with edit", "confidence": "high"}),
    ])
    policy = TogglePolicy({"calculator"})
    saver, store = InMemorySaver(), InMemoryStore()
    graph = supervisor_module.build_supervisor_graph(
        catalog,
        lambda messages: (next(replies), 5),
        policy=policy,
        checkpointer=saver,
        store=store,
    )

    paused = graph.invoke(
        {"user_input": "calc", "requested_agent": "math", "trace": [], "total_tokens": 0},
        config=_config("sup-1"),
    )
    assert calls == []
    assert paused["status"] == "awaiting_approval"
    manifest_id = paused["manifest"]["manifest_id"]
    assert paused["__interrupt__"][0].value["workflow_kind"] == "supervisor"

    resumed = graph.invoke(
        Command(resume={"decision": "edit", "edited_action": "10 + 5"}),
        config=_config("sup-1"),
    )
    assert calls == [("calculator", "10 + 5")]
    assert resumed["manifest"]["manifest_id"] == manifest_id
    assert resumed["status"] == "completed"
    assert resumed["final_answer"] == "Done with edit"

    # What-if rewind from request_approval to reject never calls calculator again
    before_decision = next(c for c in list_checkpoints(graph, "sup-1") if c["next"] == ("request_approval",))
    whatif = rewind(
        graph,
        "sup-1",
        before_decision["checkpoint_id"],
        update={"status": "rejected", "approval": {"decision": "reject", "reason": "Stop"}},
        as_node="request_approval",
    )
    assert whatif["status"] == "rejected"
    assert whatif["final_answer"] == "Action rejected: Stop"
    assert calls == [("calculator", "10 + 5")]

    # Policy revocation mid-pause blocks execution even when approved
    calls.clear()
    policy2 = TogglePolicy({"calculator"})
    graph2 = supervisor_module.build_supervisor_graph(
        catalog,
        lambda messages: (json.dumps({"action": "tool", "tool": "calculator", "input": "1+1"}), 5),
        policy=policy2,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )
    graph2.invoke(
        {"user_input": "calc", "requested_agent": "math", "trace": [], "total_tokens": 0},
        config=_config("sup-revoke"),
    )
    policy2.allowed_tools.clear()
    blocked = graph2.invoke(Command(resume={"decision": "approve"}), config=_config("sup-revoke"))
    assert calls == []
    assert blocked["status"] == "failed"
    assert blocked["policy_denied"] is True
    assert "not permitted" in blocked["final_answer"]


# ── API integration (/chat/agent, /chat/agent/stream, /agents/hitl/resume) ───


@pytest.fixture
def api_world(monkeypatch: pytest.MonkeyPatch, hitl_runtime, hitl_ledger):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    _patch_agent_prompts(monkeypatch)
    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)

    @contextmanager
    def org_experiment(settings, tenant_id, name):
        yield None, "exp-1"

    monkeypatch.setattr(routes_module, "org_experiment", org_experiment)
    monkeypatch.setattr(
        routes_module,
        "route_agent_model",
        lambda question, **kw: {
            "task_type": "tool",
            "selected_model": "m",
            "routing_model": None,
            "routing_source": "rule",
            "routing_reason": "r",
            "routing_tokens": 0,
        },
    )

    class NullSpan:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def set_inputs(self, inputs): ...
        def set_outputs(self, outputs): ...
        def set_attribute(self, key, value): ...

    monkeypatch.setattr(routes_module.mlflow, "start_span", lambda **kw: NullSpan())
    monkeypatch.setattr(routes_module.mlflow, "update_current_trace", lambda **kw: None)
    monkeypatch.setattr(agent_module.mlflow, "start_run", lambda **kw: NullSpan())
    monkeypatch.setattr(agent_module.mlflow, "log_params", lambda *a, **k: None)
    monkeypatch.setattr(agent_module.mlflow, "log_metrics", lambda *a, **k: None)
    monkeypatch.setattr(agent_module.mlflow, "log_text", lambda *a, **k: None)

    app.dependency_overrides.clear()
    current = {"user": AuthenticatedUser("alice", "org_a", "admin", email="alice@example.com")}
    app.dependency_overrides[current_user] = lambda: current["user"]
    app.dependency_overrides[hitl_checkpointer_dependency] = lambda: hitl_runtime.saver
    app.dependency_overrides[hitl_store_dependency] = lambda: hitl_runtime.store

    yield SimpleNamespace(
        client=TestClient(app),
        as_user=lambda u: current.__setitem__("user", u),
        ledger=hitl_ledger,
    )
    app.dependency_overrides.clear()


def test_chat_agent_pauses_records_ledger_and_resumes_through_hitl_endpoint(
    api_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(agent_module, "run_tool", lambda name, value: calls.append(f"{name}:{value}") or "search results")
    replies = iter([
        json.dumps({"tool": "web_search", "input": "python 3.13"}),
        json.dumps({"answer": "Python 3.13 is out.", "confidence": "high"}),
    ])
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (next(replies), 5))
    monkeypatch.setattr(routes_module, "live_run_policy", lambda *a, **kw: TogglePolicy({"web_search"}))

    started = api_world.client.post("/chat/agent", json={"question": "search python 3.13", "agent": "agent"})
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "awaiting_approval"
    assert body["final_answer"] == ""
    assert body["thread_id"]
    assert body["pending_approval"]["tool"] == "web_search"
    assert body["pending_approval"]["workflow_kind"] == "agent"
    assert calls == []

    thread_id = body["thread_id"]
    ledger_row = api_world.ledger.threads[("org_a", thread_id)]
    assert ledger_row.workflow_kind == "agent"
    assert ledger_row.tool_name == "web_search"
    assert ledger_row.status == "awaiting_approval"

    # Another user in the same tenant cannot resume someone else's approval thread (404 concealed)
    api_world.as_user(AuthenticatedUser("bob", "org_a", "admin", email="bob@example.com"))
    denied = api_world.client.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"})
    assert denied.status_code == 404
    assert calls == []

    # Original owner approves and resumes the exact agent graph
    api_world.as_user(AuthenticatedUser("alice", "org_a", "admin", email="alice@example.com"))
    resumed = api_world.client.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"})
    assert resumed.status_code == 200, resumed.text
    res_body = resumed.json()
    assert res_body["status"] == "completed"
    assert res_body["workflow_kind"] == "agent"
    assert res_body["final_answer"] == "Python 3.13 is out."
    assert calls == ["web_search:python 3.13"]
    assert api_world.ledger.threads[("org_a", thread_id)].status == "completed"

    history = api_world.client.get("/agents/hitl/history", params={"thread_id": thread_id})
    assert history.status_code == 200
    assert any(cp["next"] == ["request_approval"] for cp in history.json()["checkpoints"])


def test_chat_agent_stream_emits_approval_required_event(
    api_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (json.dumps({"tool": "web_search", "input": "langgraph"}), 5))
    monkeypatch.setattr(routes_module, "live_run_policy", lambda *a, **kw: TogglePolicy({"web_search"}))

    events: list[tuple[str, dict]] = []
    kind = None
    with api_world.client.stream("POST", "/chat/agent/stream", json={"question": "search langgraph", "agent": "agent"}) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("event:"):
                kind = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and kind:
                events.append((kind, json.loads(line.split(":", 1)[1])))
                kind = None

    names = [k for k, _ in events]
    assert "approval_required" in names
    assert names.index("approval_required") < names.index("done")
    approval_payload = dict(events)["approval_required"]
    done_payload = dict(events)["done"]
    assert approval_payload["tool"] == "web_search"
    assert approval_payload["thread_id"] == done_payload["thread_id"]
    assert done_payload["status"] == "awaiting_approval"


def test_run_once_does_not_cache_transient_tool_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_agent_prompts(monkeypatch)
    attempts: list[str] = []

    def flaky_tool(name: str, value: str) -> str:
        attempts.append(value)
        if len(attempts) == 1:
            return "tool error: transient timeout"
        return "recovered result"

    monkeypatch.setattr(agent_module, "run_tool", flaky_tool)
    replies = iter([
        json.dumps({"tool": "web_search", "input": "status"}),
        json.dumps({"answer": "First try failed", "confidence": "low"}),
    ])
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (next(replies), 5))
    saver, store = InMemorySaver(), InMemoryStore()
    graph = agent_module.build_graph(checkpointer=saver, store=store)

    graph.invoke({"user_input": "status?", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("flaky"))
    first = graph.invoke(Command(resume={"decision": "approve"}), config=_config("flaky"))
    assert first["tool_result"] == "tool error: transient timeout"
    assert first["replayed"] is False

    before_exec = next(c for c in list_checkpoints(graph, "flaky") if c["next"] == ("execute_tool",))
    monkeypatch.setattr(agent_module, "_chat", lambda messages: (json.dumps({"answer": "Recovered!", "confidence": "high"}), 5))
    second = rewind(graph, "flaky", before_exec["checkpoint_id"])
    assert len(attempts) == 2
    assert second["tool_result"] == "recovered result"
    assert second["replayed"] is False


def test_agent_freezes_answer_prompt_across_pause_and_reassesses_edited_risk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts = {
        "agent_router": PromptTemplate("agent_router", "v1", "", "Tools:\n{{ tool_catalog }}\nQ: {{ user_input }}"),
        "agent_answer": PromptTemplate("agent_answer", "v1", "", "V1 ANSWER {{ user_input }}"),
        "agent_answer_tool": PromptTemplate("agent_answer_tool", "v1", "", "V1 TOOL {{ tool_result }}"),
        "agent_answer_plain": PromptTemplate("agent_answer_plain", "v1", "", "V1 PLAIN {{ tool_result }}"),
    }
    seen_prompts: list[str] = []

    def fake_chat(messages):
        content = messages[-1]["content"]
        seen_prompts.append(content)
        if "Tools:" in content:
            return json.dumps({"tool": "web_search", "input": "normal query"}), 5
        return json.dumps({"answer": "done", "confidence": "high"}), 7

    monkeypatch.setattr(agent_module.registry, "get", lambda name, tenant_id=None: prompts[name])
    monkeypatch.setattr(agent_module, "_chat", fake_chat)
    monkeypatch.setattr(agent_module, "run_tool", lambda name, value: "ok")
    graph = agent_module.build_graph(checkpointer=InMemorySaver(), store=InMemoryStore())

    graph.invoke({"user_input": "q", "retry_count": 0, "trace": [], "total_tokens": 0}, config=_config("freeze"))
    # Edit registry prompt while paused: resumed run must still render V1 TOOL!
    prompts["agent_answer_tool"] = PromptTemplate("agent_answer_tool", "v2", "", "V2 DRIFTED {{ tool_result }}")

    resumed = graph.invoke(
        Command(resume={"decision": "edit", "edited_action": "delete prod database"}),
        config=_config("freeze"),
    )
    assert any("V1 TOOL ok" in p for p in seen_prompts)
    assert not any("V2 DRIFTED" in p for p in seen_prompts)
    assert resumed["risk_level"] == "high"


def test_hitl_api_edge_cases_redaction_double_claim_rewind_guard_and_tokens(
    api_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ai_engineer_lab.api import chat_history as chat_history_module
    from ai_engineer_lab.clients.usage import record as record_usage

    saved_turns: list[dict] = []

    class FakeHistorySession:
        def __init__(self, settings, user, *, conversation_id=None, documents=False):
            self.conversation_id = conversation_id or "a" * 32

        def save(self, question, answer, **kwargs):
            saved_turns.append({"conversation_id": self.conversation_id, "question": question, "answer": answer, **kwargs})
            return {"history_saved": True, "conversation_id": self.conversation_id, "message_seq": 2}

    monkeypatch.setattr(routes_module, "ChatHistorySession", FakeHistorySession)
    monkeypatch.setattr(chat_history_module, "ChatHistorySession", FakeHistorySession)
    monkeypatch.setattr(agent_module, "run_tool", lambda name, value: "search ok")
    monkeypatch.setattr(routes_module, "live_run_policy", lambda *a, **kw: TogglePolicy({"web_search"}))

    def fake_chat(messages):
        content = messages[-1]["content"]
        if "Tools:" in content:
            return json.dumps({"tool": "web_search", "input": "contact jane.doe@example.com"}), 5
        record_usage(SimpleNamespace(prompt_tokens=6, completion_tokens=4, total_tokens=10), model="m")
        return json.dumps({"answer": "Done cleanly", "confidence": "high"}), 10

    monkeypatch.setattr(agent_module, "_chat", fake_chat)

    started = api_world.client.post("/chat/agent", json={"question": "look up contact", "agent": "agent"})
    assert started.status_code == 200
    body = started.json()
    thread_id = body["thread_id"]
    # Redacted input is flagged so UI never prefills [REDACTED] into the edit box.
    assert body["pending_approval"]["tool_input_redacted"] is True
    assert "jane.doe@example.com" not in body["pending_approval"]["tool_input"]
    # Attach a conversation_id to verify resumed save.
    from dataclasses import replace
    row = api_world.ledger.threads[("org_a", thread_id)]
    api_world.ledger.threads[("org_a", thread_id)] = replace(row, conversation_id="a" * 32)

    # Rewind with decision override on a checkpoint NOT at request_approval -> 409.
    history = api_world.client.get("/agents/hitl/history", params={"thread_id": thread_id}).json()["checkpoints"]
    non_approval = next(c for c in history if c["next"] != ["request_approval"])
    bad_rewind = api_world.client.post(
        "/agents/hitl/rewind",
        json={"thread_id": thread_id, "checkpoint_id": non_approval["checkpoint_id"], "decision": "reject"},
    )
    assert bad_rewind.status_code == 409

    # Approve with spurious edited_action: ignored by ledger & resumed answer counts tokens + saves history.
    resumed = api_world.client.post(
        "/agents/hitl/resume",
        json={"thread_id": thread_id, "decision": "approve", "edited_action": "ignored"},
    )
    assert resumed.status_code == 200, resumed.text
    res_body = resumed.json()
    assert res_body["total_tokens"] == 10
    assert res_body["conversation_id"] == "a" * 32
    assert res_body["message_seq"] == 2
    assert api_world.ledger.threads[("org_a", thread_id)].edited_action is None
    assert saved_turns and saved_turns[0]["answer"] == "Done cleanly"

    # Second concurrent/duplicate resume fails with 409.
    dup = api_world.client.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"})
    assert dup.status_code == 409


def test_hitl_resume_allows_empty_edit_for_zero_arg_tool() -> None:
    from ai_engineer_lab.graphs.hitl_agent import validate_decision

    with pytest.raises(ValueError, match="edited_action"):
        validate_decision({"decision": "edit", "edited_action": "   "})
    assert validate_decision({"decision": "edit", "edited_action": ""}, allow_empty_edit=True)["decision"] == "edit"


def test_claim_decision_blocks_concurrent_second_claim(hitl_ledger) -> None:
    from ai_engineer_lab.persistence.hitl_ledger import Actor

    ledger = hitl_ledger.ledger("org_a")
    alice = Actor("alice", "alice@example.com", "admin")
    ledger.record_proposal("t-race", alice, "req", workflow_kind="agent")
    ledger.record_proposed(
        "t-race",
        proposed_action="web_search: x",
        risk_level="medium",
        risk_explanation="external",
        status="awaiting_approval",
    )
    assert ledger.claim_decision("t-race", alice, "approve", edited_action="should_be_ignored") is True
    assert hitl_ledger.threads[("org_a", "t-race")].edited_action is None
    assert ledger.claim_decision("t-race", alice, "reject") is False

    ledger.release_decision("t-race", error="DeadlineExceeded")
    released = hitl_ledger.threads[("org_a", "t-race")]
    assert released.status == "awaiting_approval"
    assert released.decision is None
    assert ledger.claim_decision("t-race", alice, "reject", reason="retry") is True

