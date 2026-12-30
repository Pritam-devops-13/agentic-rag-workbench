from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ai_engineer_lab.graphs.hitl_agent import build_graph
from ai_engineer_lab.graphs.time_travel import list_checkpoints, rewind


class RecordingExecutor:
    def __init__(self) -> None:
        self.actions: list[str] = []

    def execute(self, action: str) -> str:
        self.actions.append(action)
        return f"executed: {action}"


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def test_graph_interrupts_before_execution_then_runs_after_approval() -> None:
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("approve-thread")

    paused = graph.invoke({"request": "publish report"}, config=config)

    assert executor.actions == []
    assert paused["status"] == "awaiting_approval"
    assert paused["__interrupt__"][0].value["proposed_action"] == "publish report"

    completed = graph.invoke(Command(resume={"decision": "approve"}), config=config)

    assert executor.actions == ["publish report"]
    assert completed["status"] == "completed"
    assert completed["final_answer"] == "executed: publish report"


def test_rejection_never_executes_action() -> None:
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("reject-thread")
    graph.invoke({"request": "publish report"}, config=config)

    completed = graph.invoke(
        Command(resume={"decision": "reject", "reason": "Needs review"}),
        config=config,
    )

    assert executor.actions == []
    assert completed["status"] == "rejected"
    assert completed["final_answer"] == "Action rejected: Needs review"


def test_human_can_edit_action_before_execution() -> None:
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("edit-thread")
    graph.invoke({"request": "publish everything"}, config=config)

    completed = graph.invoke(
        Command(resume={"decision": "edit", "edited_action": "publish summary only"}),
        config=config,
    )

    assert executor.actions == ["publish summary only"]
    assert completed["executed_action"] == "publish summary only"


def test_rewind_replays_a_thread_without_double_executing_the_action() -> None:
    """Literally replaying a thread from before `execute` ran must not
    re-invoke the action a second time — run_once's idempotency guard should
    return the first call's persisted result instead."""
    executor = RecordingExecutor()
    store = InMemoryStore()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor, store=store)
    config = _config("rewind-thread")
    graph.invoke({"request": "publish report"}, config=config)
    graph.invoke(Command(resume={"decision": "approve"}), config=config)

    assert executor.actions == ["publish report"]

    checkpoints = list_checkpoints(graph, "rewind-thread")
    before_execute = [c for c in checkpoints if c["next"] == ("execute",)][0]

    replayed = rewind(graph, "rewind-thread", before_execute["checkpoint_id"])

    assert replayed["status"] == "completed"
    assert replayed["final_answer"] == "executed: publish report"
    assert executor.actions == ["publish report"]  # NOT executed twice


def test_history_lists_every_checkpoint_the_thread_passed_through() -> None:
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("history-thread")
    graph.invoke({"request": "publish report"}, config=config)
    graph.invoke(Command(resume={"decision": "approve"}), config=config)

    checkpoints = list_checkpoints(graph, "history-thread")
    next_values = {c["next"] for c in checkpoints}

    assert ("request_approval",) in next_values
    assert ("execute",) in next_values
    assert () in next_values  # final, completed checkpoint


def test_rewind_what_if_replays_a_different_decision() -> None:
    """Rewinding to the pre-decision checkpoint with `update`/`as_node`
    should genuinely re-run route_after_approval + reject — not just echo
    back the forced values (which was the bug in the original Command(goto=)
    design: it silently returned fabricated state without executing anything)."""
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("whatif-thread")
    graph.invoke({"request": "publish report"}, config=config)
    graph.invoke(Command(resume={"decision": "approve"}), config=config)

    assert executor.actions == ["publish report"]

    checkpoints = list_checkpoints(graph, "whatif-thread")
    before_decision = [c for c in checkpoints if c["next"] == ("request_approval",)][0]

    whatif = rewind(
        graph,
        "whatif-thread",
        before_decision["checkpoint_id"],
        update={"status": "rejected", "approval": {"decision": "reject", "reason": "changed my mind"}},
        as_node="request_approval",
    )

    assert whatif["status"] == "rejected"
    assert whatif["final_answer"] == "Action rejected: changed my mind"
    assert executor.actions == ["publish report"]  # execute() never ran on this branch


# ── risk-based approval ──────────────────────────────────────────────────────


def test_low_risk_action_auto_approves_and_never_interrupts() -> None:
    """A benign request should execute immediately — no interrupt(), no
    __interrupt__ in the result, no pending approval to resume."""
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("low-risk-thread")

    result = graph.invoke({"request": "Summarize this document for me"}, config=config)

    assert "__interrupt__" not in result
    assert result["status"] == "completed"
    assert result["risk_level"] == "low"
    assert result["approval"]["decision"] == "auto_approved"
    assert executor.actions == ["Summarize this document for me"]
    assert result["final_answer"] == "executed: Summarize this document for me"


def test_high_risk_action_still_requires_human_approval() -> None:
    """Confirms risk-based routing didn't remove the interrupt for risky actions."""
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("high-risk-thread")

    paused = graph.invoke({"request": "Delete the staging database"}, config=config)

    assert paused["status"] == "awaiting_approval"
    assert paused["risk_level"] == "high"
    assert executor.actions == []
    assert paused["__interrupt__"][0].value["proposed_action"] == "Delete the staging database"


def test_medium_risk_action_also_requires_approval() -> None:
    executor = RecordingExecutor()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor)
    config = _config("medium-risk-thread")

    paused = graph.invoke({"request": "Update the ticket status"}, config=config)

    assert paused["status"] == "awaiting_approval"
    assert paused["risk_level"] == "medium"


def test_auto_approved_action_is_idempotent_on_replay() -> None:
    """Rewinding past an auto-approved execute must
    not re-run the action, exactly like a human-approved one wouldn't."""
    executor = RecordingExecutor()
    store = InMemoryStore()
    graph = build_graph(checkpointer=InMemorySaver(), executor=executor, store=store)
    config = _config("low-risk-replay-thread")

    graph.invoke({"request": "Summarize this document for me"}, config=config)
    assert executor.actions == ["Summarize this document for me"]

    checkpoints = list_checkpoints(graph, "low-risk-replay-thread")
    before_execute = [c for c in checkpoints if c["next"] == ("execute",)][0]

    replayed = rewind(graph, "low-risk-replay-thread", before_execute["checkpoint_id"])

    assert replayed["status"] == "completed"
    assert replayed["replayed"] is True
    assert executor.actions == ["Summarize this document for me"]  # not executed twice
