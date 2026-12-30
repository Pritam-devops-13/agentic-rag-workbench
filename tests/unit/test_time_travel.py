from __future__ import annotations

from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.memory import InMemoryStore

from ai_engineer_lab.graphs.time_travel import idempotency_key, list_checkpoints, rewind, run_once


class _State(TypedDict, total=False):
    choice: str
    log: list[str]


def _build_routed_graph():
    def router(state: _State) -> dict:
        return {"choice": "a", "log": state.get("log", []) + ["router"]}

    def node_a(state: _State) -> dict:
        return {"log": state.get("log", []) + ["a"]}

    def node_b(state: _State) -> dict:
        return {"log": state.get("log", []) + ["b"]}

    def route(state: _State) -> str:
        return state["choice"]

    builder = StateGraph(_State)
    builder.add_node("router", router)
    builder.add_node("a", node_a)
    builder.add_node("b", node_b)
    builder.add_edge(START, "router")
    builder.add_conditional_edges("router", route, {"a": "a", "b": "b"})
    builder.add_edge("a", END)
    builder.add_edge("b", END)
    return builder.compile(checkpointer=InMemorySaver())


def test_idempotency_key_is_stable_and_distinguishes_inputs() -> None:
    assert idempotency_key("t1", "publish report") == idempotency_key("t1", "publish report")
    assert idempotency_key("t1", "publish report") != idempotency_key("t1", "delete report")
    assert idempotency_key("t1", "x") != idempotency_key("t2", "x")


def test_run_once_executes_fn_only_on_first_call() -> None:
    store = InMemoryStore()
    calls: list[str] = []

    def fn() -> str:
        calls.append("ran")
        return "the-result"

    result1, replayed1 = run_once(store, "thread-1", "key-a", fn)
    result2, replayed2 = run_once(store, "thread-1", "key-a", fn)

    assert result1 == "the-result"
    assert result2 == "the-result"
    assert replayed1 is False
    assert replayed2 is True
    assert calls == ["ran"]  # fn only ever actually ran once


def test_run_once_is_scoped_per_thread_and_key() -> None:
    store = InMemoryStore()
    calls: list[str] = []

    def fn() -> str:
        calls.append("ran")
        return "result"

    run_once(store, "thread-1", "key-a", fn)
    run_once(store, "thread-2", "key-a", fn)  # different thread, same key -> runs again
    run_once(store, "thread-1", "key-b", fn)  # same thread, different key -> runs again

    assert calls == ["ran", "ran", "ran"]


def test_list_checkpoints_returns_full_history_with_next_and_values() -> None:
    graph = _build_routed_graph()
    config = {"configurable": {"thread_id": "hist-1"}}
    graph.invoke({"log": []}, config=config)

    checkpoints = list_checkpoints(graph, "hist-1")

    steps = [c["step"] for c in checkpoints]
    assert steps == sorted(steps, reverse=True)  # most recent first
    assert any(c["next"] == ("router",) for c in checkpoints)
    assert any(c["next"] == ("a",) for c in checkpoints)
    final = [c for c in checkpoints if c["next"] == ()][0]
    assert final["values"]["log"] == ["router", "a"]


def test_rewind_literal_replay_reproduces_original_result() -> None:
    graph = _build_routed_graph()
    config = {"configurable": {"thread_id": "replay-1"}}
    original = graph.invoke({"log": []}, config=config)

    checkpoints = list_checkpoints(graph, "replay-1")
    start_checkpoint = [c for c in checkpoints if c["next"] == ("router",)][0]

    replayed = rewind(graph, "replay-1", start_checkpoint["checkpoint_id"])

    assert replayed["log"] == original["log"]


def test_rewind_with_update_forks_a_different_outcome() -> None:
    graph = _build_routed_graph()
    config = {"configurable": {"thread_id": "fork-1"}}
    original = graph.invoke({"log": []}, config=config)
    assert original["choice"] == "a"

    checkpoints = list_checkpoints(graph, "fork-1")
    before_branch = [c for c in checkpoints if c["next"] == ("a",)][0]

    forked = rewind(graph, "fork-1", before_branch["checkpoint_id"], update={"choice": "b"}, as_node="router")

    assert forked["choice"] == "b"
    assert forked["log"] == ["router", "b"]
