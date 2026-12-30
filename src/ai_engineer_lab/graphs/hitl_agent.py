"""Durable human approval with LangGraph interrupts and checkpoints."""

from __future__ import annotations

import argparse
from typing import Any, Literal, Protocol, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, interrupt

from ai_engineer_lab.graphs.risk import AUTO_APPROVE_LEVELS, RiskLevel, assess_risk
from ai_engineer_lab.graphs.time_travel import idempotency_key, list_checkpoints, rewind, run_once
from ai_engineer_lab.persistence import postgres_checkpointer, postgres_long_term_store


class ApprovalDecision(TypedDict, total=False):
    """Value supplied by a human when resuming an interrupted graph, or
    synthesized by propose() itself when risk-based approval auto-approves
    (decision="auto_approved") without ever calling interrupt()."""

    decision: Literal["approve", "reject", "edit", "auto_approved"]
    edited_action: str
    reason: str


class HitlState(TypedDict, total=False):
    """State persisted while the graph waits for a human decision."""

    request: str
    proposed_action: str
    approval: ApprovalDecision
    executed_action: str
    action_result: str
    final_answer: str
    status: Literal["awaiting_approval", "approved", "rejected", "completed"]
    replayed: bool
    risk_level: RiskLevel
    risk_explanation: str


class ActionExecutor(Protocol):
    def execute(self, action: str) -> str: ...


class DemoActionExecutor:
    """Safe executor used by the learning CLI; it performs no external side effect."""

    def execute(self, action: str) -> str:
        return f"Demo execution completed: {action}"


def _validate_edited_action(value: dict[str, Any], *, allow_empty_edit: bool) -> str:
    raw_edit = value.get("edited_action")
    if raw_edit is None:
        if not allow_empty_edit:
            raise ValueError("edited_action is required when decision is 'edit'")
        return ""
    if not isinstance(raw_edit, str):
        raise ValueError("edited_action must be a string")
    if not allow_empty_edit and not raw_edit.strip():
        raise ValueError("edited_action is required when decision is 'edit'")
    return raw_edit


def validate_decision(value: Any, *, allow_empty_edit: bool = False) -> ApprovalDecision:
    if not isinstance(value, dict):
        raise ValueError("approval response must be an object")
    decision = value.get("decision")
    if decision not in {"approve", "reject", "edit"}:
        raise ValueError("decision must be 'approve', 'reject', or 'edit'")
    cleaned: ApprovalDecision = {"decision": decision}
    if "reason" in value and value["reason"] is not None:
        if not isinstance(value["reason"], str):
            raise ValueError("reason must be a string")
        cleaned["reason"] = value["reason"]
    if decision == "edit":
        cleaned["edited_action"] = _validate_edited_action(
            value, allow_empty_edit=allow_empty_edit
        )
    return cast(ApprovalDecision, cleaned)


_validate_decision = validate_decision


def build_graph(
    *,
    checkpointer: Any,
    executor: ActionExecutor | None = None,
    store: BaseStore | None = None,
) -> Any:
    """Compile an interruptible graph; a checkpointer is mandatory for resumption.

    ``store`` backs the idempotency guard on ``execute``. It defaults to an
    in-process ``InMemoryStore``, which is fine for a single run but does not
    survive a process restart. Pass a durable store (for example,
    ``postgres_long_term_store()``) whenever a rewind/replay could plausibly
    happen from a different process than the one that first ran ``execute``.
    """
    action_executor = executor or DemoActionExecutor()
    idempotency_store = store or InMemoryStore()

    def propose(state: HitlState) -> dict[str, Any]:
        """Propose the action and classify its risk.

        A low-risk action is auto-approved here without calling
        ``interrupt()``, so the router sends it straight to execution.
        Medium- and high-risk actions require explicit approval.
        """
        action = state["request"].strip()
        if not action:
            raise ValueError("request must not be empty")

        risk = assess_risk(action)
        update: dict[str, Any] = {
            "proposed_action": action,
            "risk_level": risk.level,
            "risk_explanation": risk.explanation,
        }
        if risk.level in AUTO_APPROVE_LEVELS:
            update["status"] = "approved"
            update["approval"] = {"decision": "auto_approved", "reason": risk.explanation}
        else:
            update["status"] = "awaiting_approval"
        return update

    def route_after_propose(state: HitlState) -> Literal["request_approval", "execute"]:
        return "execute" if state.get("status") == "approved" else "request_approval"

    def request_approval(state: HitlState) -> dict[str, Any]:
        """Collect the human's decision only — routing is a SEPARATE node
        (route_after_approval, below), not a Command(goto=...) returned from
        here.

        Keeping decision and routing in separate nodes enables what-if rewind:
        ``update_state(as_node="request_approval")`` can replay only through
        registered edges, while a dynamic ``Command.goto`` is not registered.
        The static conditional edge gives ``update_state`` a route to follow.
        """
        response = interrupt(
            {
                "kind": "action_approval",
                "question": "Approve the proposed action?",
                "proposed_action": state["proposed_action"],
                "allowed_decisions": ["approve", "reject", "edit"],
            }
        )
        approval = _validate_decision(response)
        if approval["decision"] == "reject":
            return {"approval": approval, "status": "rejected"}
        action = (
            approval["edited_action"].strip()
            if approval["decision"] == "edit"
            else state["proposed_action"]
        )
        return {"approval": approval, "proposed_action": action, "status": "approved"}

    def route_after_approval(state: HitlState) -> Literal["execute", "reject"]:
        return "execute" if state.get("status") == "approved" else "reject"

    def execute(state: HitlState, config: RunnableConfig) -> HitlState:
        """Run the approved action at most once per (thread, action).

        Without this guard, rewinding to a checkpoint before ``execute`` and
        replaying forward (or a crash-and-resume that re-enters this node)
        would call ``action_executor.execute`` a second time for the same
        approved action. ``run_once`` makes that a no-op: the second call
        returns the first call's persisted result instead of re-executing.
        """
        action = state["proposed_action"]
        thread_id = config["configurable"]["thread_id"]
        key = idempotency_key(thread_id, action)
        result, replayed = run_once(idempotency_store, thread_id, key, lambda: action_executor.execute(action))
        return {
            "executed_action": action,
            "action_result": result,
            "final_answer": result,
            "status": "completed",
            # DemoActionExecutor's output is deterministic — the same string
            # comes back whether this is a fresh execution or a replayed one
            # — so this flag is what actually makes the guard observable from
            # outside the process (a test, an API caller) rather than just
            # internally correct.
            "replayed": replayed,
        }

    def reject(state: HitlState) -> dict[str, str]:
        reason = state.get("approval", {}).get("reason", "No reason provided")
        return {"final_answer": f"Action rejected: {reason}", "status": "rejected"}

    builder = StateGraph(HitlState)
    builder.add_node("propose", propose)
    builder.add_node("request_approval", request_approval)
    builder.add_node("execute", execute)
    builder.add_node("reject", reject)
    builder.add_edge(START, "propose")
    builder.add_conditional_edges(
        "propose", route_after_propose, {"request_approval": "request_approval", "execute": "execute"}
    )
    builder.add_conditional_edges(
        "request_approval", route_after_approval, {"execute": "execute", "reject": "reject"}
    )
    builder.add_edge("execute", END)
    builder.add_edge("reject", END)
    return builder.compile(checkpointer=checkpointer)


def _print_interrupt(result: dict[str, Any], thread_id: str) -> None:
    interrupts = result.get("__interrupt__", ())
    if not interrupts:
        print(result.get("final_answer", result))
        return
    payload = interrupts[0].value
    print("Approval required")
    print(f"Thread: {thread_id}")
    print(f"Proposed action: {payload['proposed_action']}")
    print("Resume with: approve, reject, or edit")


def _print_checkpoints(checkpoints: list[dict[str, Any]]) -> None:
    for entry in checkpoints:
        status = entry["values"].get("status", "(no state yet)")
        print(
            f"step={entry['step']:>3}  checkpoint_id={entry['checkpoint_id']}  "
            f"next={entry['next']}  status={status}"
        )


def _build_rewind_update(args: argparse.Namespace) -> dict[str, Any] | None:
    if not args.decision:
        return None
    decision: ApprovalDecision = {"decision": args.decision, "reason": args.reason}
    update: dict[str, Any] = {
        "approval": decision,
        "status": "rejected" if args.decision == "reject" else "approved",
    }
    if args.decision == "edit":
        update["proposed_action"] = args.edited_action
        decision["edited_action"] = args.edited_action
    return update


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the durable HITL approval graph")
    subparsers = parser.add_subparsers(dest="command", required=True)

    propose_parser = subparsers.add_parser("propose", help="Propose an action and pause")
    propose_parser.add_argument("request", help="Action that requires approval")
    propose_parser.add_argument("--thread-id", required=True)

    resume_parser = subparsers.add_parser("resume", help="Resume a paused approval")
    resume_parser.add_argument("decision", choices=("approve", "reject", "edit"))
    resume_parser.add_argument("--thread-id", required=True)
    resume_parser.add_argument("--edited-action")
    resume_parser.add_argument("--reason", default="")

    history_parser = subparsers.add_parser("history", help="List a thread's checkpoints")
    history_parser.add_argument("--thread-id", required=True)

    rewind_parser = subparsers.add_parser(
        "rewind",
        help=(
            "Fork a thread from an earlier checkpoint and replay forward "
            "from it — literally by default, or with --decision to replay as "
            "though the human had chosen differently at that checkpoint"
        ),
    )
    rewind_parser.add_argument("--thread-id", required=True)
    rewind_parser.add_argument("--checkpoint-id", required=True, help="From `history`'s output")
    rewind_parser.add_argument(
        "--decision",
        choices=("approve", "reject", "edit"),
        help="Optional: replay as though the human decided differently at this checkpoint",
    )
    rewind_parser.add_argument("--edited-action")
    rewind_parser.add_argument("--reason", default="")
    args = parser.parse_args()

    if args.command in {"resume", "rewind"} and args.decision == "edit" and not args.edited_action:
        parser.error("--edited-action is required for an edit decision")

    with postgres_checkpointer() as checkpointer, postgres_long_term_store() as store:
        graph = build_graph(checkpointer=checkpointer, store=store)
        config = {"configurable": {"thread_id": args.thread_id}}

        if args.command == "propose":
            result = graph.invoke({"request": args.request}, config=config)
            _print_interrupt(result, args.thread_id)
            return

        if args.command == "history":
            _print_checkpoints(list_checkpoints(graph, args.thread_id))
            return

        if args.command == "rewind":
            update = _build_rewind_update(args)
            result = rewind(
                graph,
                args.thread_id,
                args.checkpoint_id,
                update=update,
                as_node="request_approval" if update else None,
            )
            print(result.get("final_answer", result))
            return

        decision: ApprovalDecision = {"decision": args.decision, "reason": args.reason}
        if args.edited_action:
            decision["edited_action"] = args.edited_action
        result = graph.invoke(Command(resume=decision), config=config)
        print(result.get("final_answer", result))


if __name__ == "__main__":
    main()
