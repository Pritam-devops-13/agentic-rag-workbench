"""Parallel map-reduce workflow using LangGraph's Send API and streaming.

This module dispatches a variable-length list of questions to parallel worker
invocations of the same node. ``Send`` supplies the map step, and a reducer
aggregates every result into one summary.

    START --(dispatch_workers returns list[Send])--> worker (x N, parallel)
                                                          |
                                                          v
                                                       reduce --> END

Two implementation details matter:

  1. LangGraph's SYNCHRONOUS graph.invoke()/graph.stream() genuinely runs
     Send-dispatched workers concurrently (a 4-worker x 0.5s-sleep test
     completed in ~0.51s, not ~2.0s) — real parallelism, not just async sugar
     you'd only get from ainvoke().

  2. Any state key multiple parallel workers write to in the SAME superstep
     MUST have a reducer (Annotated[..., operator.add]) or LangGraph raises
     InvalidUpdateError immediately: "Can receive only one value per step."
     This is why total_tokens below is annotated even though every other
     graph's total_tokens field (in graphs/state.py) was a plain overwrite —
     those graphs only ever had ONE node writing to it per step.

Streaming makes the parallel work observable: graph.stream(...,
stream_mode=["updates", "values"]) yields one "updates" chunk per worker as
it finishes — in COMPLETION order, not dispatch order, proving they really
ran independently — plus "values" chunks giving the full state snapshot,
whose last one is used as this run's final result (no second invoke() needed).
"""
from __future__ import annotations

import argparse
import operator
import time
from collections.abc import Iterator
from typing import Annotated, Any, TypedDict, cast

import mlflow
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from ai_engineer_lab.clients.llm import get_llm_client, get_llm_model
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.graphs._helpers import chat_completion, extract_json
from ai_engineer_lab.graphs.guards import TokenBudgetExceeded, guard_token_budget, safe_run_tool
from ai_engineer_lab.graphs.tools import TOOLS, run_tool, tool_catalog, tool_timeout
from ai_engineer_lab.tracking.mlflow_setup import setup_experiment

EXPERIMENT_NAME = "map-reduce-agent"

# The number of workers is caller-controlled (one Send per question), so a
# per-worker budget bounds spend even when the fan-out size varies.
MAX_TOKEN_BUDGET_PER_WORKER = 2000


# ── state ────────────────────────────────────────────────────────────────────

class MapReduceState(TypedDict, total=False):
    """Local to this file — a map-reduce run has a different shape than the
    single-question AgentState (a list of inputs in, one summary out), so
    there's no reason to force it into the shared graphs/state.py schema.

    worker_results and total_tokens both use operator.add because MULTIPLE
    workers write to them in the same superstep (see module docstring for
    the empirical proof this is required, not optional).
    """

    questions: list[str]
    worker_results: Annotated[list[dict], operator.add]
    total_tokens: Annotated[int, operator.add]
    summary: str


class WorkerPayload(TypedDict):
    question: str
    index: int


# ── LLM helper ────────────────────────────

def _chat(messages: list[dict]) -> tuple[str, int]:
    settings = get_settings()
    return chat_completion(
        messages,
        client=get_llm_client(),
        model=get_llm_model(settings),
        sampling_kwargs={"temperature": 0},
    )


_extract_json = extract_json


# ── map step ─────────────────────────────────────────────────────────────────

def dispatch_workers(state: MapReduceState) -> list[Send]:
    """Fan-out routing function: one Send per question, dispatched from START.

    Each Send carries its OWN small payload ({"question", "index"}) — NOT the
    full graph state — which is what worker_node below actually receives.
    """
    return [Send("worker", WorkerPayload(question=q, index=i)) for i, q in enumerate(state["questions"])]


def worker_node(state: WorkerPayload) -> dict:
    """One parallel map step: pick a tool (if any) and answer ONE question.

    Deliberately minimal — plain dict parsing, no Pydantic validation, no
    retries (Days 24/26 already covered that depth). The new thing this day
    teaches is that N of these run concurrently via Send; re-adding validation
    depth here would bury that under code you've already written three times.
    """
    question = state["question"]
    index = state["index"]
    total_tokens = 0

    router_prompt = (
        "You are a router. Choose exactly ONE tool to answer the user's question.\n"
        f"Available tools:\n{tool_catalog()}\n\n"
        'Respond with ONLY a JSON object, no prose: {"tool": "<name>", "input": "<argument>"}\n'
        'If no tool fits, use {"tool": "none", "input": ""}.\n\n'
        f'User question: "{question}"'
    )
    router_text, tokens = _chat([{"role": "user", "content": router_prompt}])
    total_tokens += tokens

    raw = _extract_json(router_text) or {}
    tool_name = str(raw.get("tool", "none")).strip().lower()
    tool_input = str(raw.get("input", "")).strip()

    tool_result = (
        safe_run_tool(lambda value: run_tool(tool_name, value), tool_input, timeout_s=tool_timeout(tool_name))
        if tool_name in TOOLS
        else None
    )

    try:
        guard_token_budget({"total_tokens": total_tokens}, MAX_TOKEN_BUDGET_PER_WORKER)
    except TokenBudgetExceeded:
        return {
            "worker_results": [
                {
                    "index": index,
                    "question": question,
                    "selected_tool": tool_name,
                    "answer": "(skipped: worker token budget exceeded before an answer could be generated)",
                }
            ],
            "total_tokens": total_tokens,
        }

    if tool_result is None:
        answer_prompt = f'Answer this question concisely: "{question}"'
    else:
        answer_prompt = f'Question: "{question}"\nTool result: {tool_result}\nAnswer in one concise sentence.'
    answer_text, tokens = _chat([{"role": "user", "content": answer_prompt}])
    total_tokens += tokens

    return {
        "worker_results": [
            {
                "index": index,
                "question": question,
                "selected_tool": tool_name,
                "answer": answer_text.strip(),
            }
        ],
        "total_tokens": total_tokens,
    }


# ── reduce step ──────────────────────────────────────────────────────────────

def reduce_node(state: MapReduceState) -> dict:
    """Aggregate all worker results into one report, in original question order.

    No LLM call here on purpose — reduce is a deterministic, free aggregation
    step. Sorting by index undoes whatever order the workers actually
    finished in (see the streaming output for that real completion order).
    """
    results = sorted(state.get("worker_results", []), key=lambda r: r["index"])
    lines = [f"Q{r['index']}: {r['question']}\n  tool={r['selected_tool']}  ->  {r['answer']}" for r in results]
    return {"summary": "\n".join(lines)}


# ── graph assembly ─────────────────────────────────────────────────────────────

def build_graph() -> CompiledStateGraph[MapReduceState, None, MapReduceState, MapReduceState]:
    builder: StateGraph[MapReduceState, None, MapReduceState, MapReduceState] = StateGraph(MapReduceState)

    # Send supplies the worker payload positionally, independently of the graph state.
    builder.add_node("worker", worker_node, input_schema=WorkerPayload)
    builder.add_node("reduce", reduce_node)

    builder.add_conditional_edges(START, dispatch_workers, ["worker"])
    builder.add_edge("worker", "reduce")
    builder.add_edge("reduce", END)

    return builder.compile()


# ── run + streaming + MLflow logging ─────────────────────────────────────────

def run_map_reduce(questions: list[str], experiment_name: str = EXPERIMENT_NAME) -> MapReduceState:
    """Dispatch all questions in parallel and print progress AS it streams in.

    Printing inside this function is deliberate: callers can watch work
    complete incrementally instead of waiting for one final result.

    stream_mode=["updates", "values"] in one pass gives both: "updates"
    chunks for the live progress lines, and the last "values" chunk as the
    final state — no second graph.invoke() needed to get the end result.
    """
    graph = build_graph()
    initial: MapReduceState = {"questions": questions, "worker_results": [], "total_tokens": 0}

    stream_log: list[str] = []
    final_state: MapReduceState | None = None
    start = time.monotonic()

    stream = cast(Iterator[tuple[str, Any]], graph.stream(initial, stream_mode=["updates", "values"]))
    for mode, chunk in stream:
        if mode != "updates":
            final_state = chunk
            continue
        for node_name, node_update in chunk.items():
            elapsed = time.monotonic() - start
            if node_name == "worker":
                result = node_update["worker_results"][0]
                line = (
                    f"[+{elapsed:5.2f}s] worker finished  "
                    f"Q{result['index']}: {result['question']!r} -> tool={result['selected_tool']}"
                )
            else:
                line = f"[+{elapsed:5.2f}s] {node_name} finished"
            print(line)
            stream_log.append(line)

    total_latency = time.monotonic() - start
    resolved_final: MapReduceState = final_state if final_state is not None else initial

    setup_experiment(experiment_name)
    settings = get_settings()
    with mlflow.start_run(run_name="map-reduce-agent"):
        mlflow.log_params({"model": get_llm_model(settings), "num_questions": len(questions)})
        mlflow.log_metrics(
            {
                "latency_s": round(total_latency, 3),
                "total_tokens": float(resolved_final.get("total_tokens", 0)),
            }
        )
        mlflow.log_text(resolved_final.get("summary", ""), "summary.txt")
        mlflow.log_text("\n".join(stream_log), "stream_log.txt")

    return resolved_final


# ── CLI ────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Fan out N questions to parallel workers, then reduce")
    parser.add_argument("questions", nargs="+", help="Two or more questions, e.g. \"What is 5+5?\" \"What is today's date?\"")
    parser.add_argument("--experiment", default=EXPERIMENT_NAME, help="MLflow experiment name")
    args = parser.parse_args()

    print(f"[info] dispatching {len(args.questions)} questions to parallel workers...\n")
    final_state = run_map_reduce(args.questions, experiment_name=args.experiment)

    print("\n── summary ────────────────────────────────────────────")
    print(final_state.get("summary", "(none)"))
    print("─────────────────────────────────────────────────────────")
    print(f"\n[ok] logged to MLflow experiment '{args.experiment}' — run `mlflow ui` to view")


if __name__ == "__main__":

    main()
