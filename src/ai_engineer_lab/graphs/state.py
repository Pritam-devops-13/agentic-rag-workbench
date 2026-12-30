from __future__ import annotations

from typing import TypedDict


class AgentState(TypedDict, total=False):
    """Shared state threaded through every node of the canonical agent graph.

    Each node reads the keys it needs and returns ONLY the keys it changed;
    LangGraph merges that partial update into the running state.

    Fields:
        user_input:    the original question from the user (set once, at START)
        selected_tool: tool name the router chose ("calculator" | "date" | "lookup" | "none")
        tool_input:    the argument the router extracted for that tool
        tool_result:   raw string output produced by executing the tool
        final_answer:  natural-language answer synthesised from the tool result
        retry_count:   times the router failed to emit a valid choice (loop guard)
        trace:         human-readable step log, collected for the MLflow artifact
        total_tokens:  cumulative LLM tokens spent across all nodes in one run
        last_error:        router's most recent validation failure reason, used
                           to build retry feedback.
        last_raw:          router's most recent raw (failed) LLM response, quoted
                           back to the model on retry.
        answer_retry_count: same idea as retry_count, scoped to the answer stage
                           so it can't collide with the router's own counter.
        answer_last_error: answer stage's most recent validation failure reason.
        answer_last_raw:   answer stage's most recent raw (failed) LLM response.
        context:           the earlier turns of a saved conversation, already rendered as a delimited block
                           (graphs/context.py); every model call puts it in front of its prompt. Absent for a
                           single question.
        answer_directly:   set by the caller when it already knows no tool is needed (the model
                           router classified the question as general or code). The router node then
                           makes no LLM call and goes straight to the answer.
        tenant_id:         the caller's organization, so each stage looks for its prompt in the organization's
                           own registry workspace before the platform's. Absent when auth is off.
        prompt_versions:   prompt name -> version label of every registry prompt this run used.

    IMPORTANT: every key a node can return must be declared here. LangGraph's
    StateGraph builds its channels from this TypedDict's schema at compile
    time; undeclared updates are dropped before the next node runs.
    """

    user_input: str
    selected_tool: str
    tool_input: str
    tool_result: str
    final_answer: str
    retry_count: int
    trace: list[str]
    total_tokens: int
    last_error: str
    last_raw: str
    answer_retry_count: int
    answer_last_error: str
    answer_last_raw: str
    answer_directly: bool
    context: str
    tenant_id: str
    prompt_versions: dict[str, str]
    # Human-in-the-loop approval state (populated when the graph runs with a checkpointer).
    approval: dict[str, str]
    proposed_action: str
    executed_action: str
    risk_level: str
    risk_explanation: str
    status: str
    replayed: bool
    policy_denied: bool
    # Captured at start/pause so resumed built-in agent runs keep the caller's model, reply style, and answer prompts.
    model: str
    reply_style: dict[str, object]
    pinned_prompts: dict[str, dict[str, str]]
