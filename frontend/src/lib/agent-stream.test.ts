import { describe, expect, it } from "vitest";

import { applyEvent, currentLabel, newRun, refusalMessage, resolveApproval, stopRun, stoppingRun, summaryLine, tools, type AgentRun } from "./agent-stream";

const play = (...events: Array<[string, Record<string, unknown>]>): AgentRun => events.reduce((run, [event, data]) => applyEvent(run, event, data), newRun());
const DONE = { agent: "agent", final_answer: "42", trace: ["a"], model: "m", total_tokens: 3 };

describe("applyEvent", () => {
  it("keeps the steps in the order they happened", () => {
    const run = play(["route", { task_type: "math", model: "haiku", source: "rule" }], ["agent", { agent: "front", version: 2 }], ["stage", { stage: "choosing_tool" }], ["tool_call", { id: 1, tool: "calculator", input: "6*7" }], ["handoff", { source: "front", target: "billing", note: "invoice" }]);
    expect(run.steps.map((step) => step.kind)).toEqual(["route", "agent", "stage", "tool", "handoff"]);
    expect(run.steps[0]).toEqual({ kind: "route", task_type: "math", model: "haiku", source: "rule" });
    expect(run.steps[1]).toEqual({ kind: "agent", agent: "front", version: 2 });
    expect(run.status).toBe("running");
  });

  it("pairs a result with its call by id, and tells a failure from a success", () => {
    const run = play(["tool_call", { id: 1, tool: "calculator", input: "1/0" }], ["tool_call", { id: 2, tool: "date", input: "" }], ["tool_result", { id: 2, ok: true, output: "2026-11-05" }], ["tool_result", { id: 1, ok: false, output: "tool error: division by zero" }]);
    expect(tools(run)).toEqual([
      { kind: "tool", id: 1, tool: "calculator", agent: undefined, input: "1/0", output: "tool error: division by zero", state: "error" },
      { kind: "tool", id: 2, tool: "date", agent: undefined, input: "", output: "2026-11-05", state: "done" }
    ]);
  });

  it("treats a result with no verdict as a success, so an older server still shows its tools", () => {
    expect(tools(play(["tool_call", { id: 1, tool: "date", input: "" }], ["tool_result", { id: 1, output: "x" }]))[0].state).toBe("done");
  });

  it("finishes with the answer the API returns", () => {
    const run = play(["tool_call", { id: 1, tool: "date", input: "" }], ["tool_result", { id: 1, ok: true, output: "x" }], ["done", DONE]);
    expect(run.status).toBe("done");
    expect(run.result?.final_answer).toBe("42");
  });

  it("shows a tool that never got its result as failed, not spinning, once the run is over", () => {
    expect(tools(play(["tool_call", { id: 1, tool: "date", input: "" }], ["done", DONE]))[0].state).toBe("error");
    const failed = play(["tool_call", { id: 1, tool: "date", input: "" }], ["error", { message: "boom" }]);
    expect(failed.status).toBe("error");
    expect(failed.error).toBe("boom");
    expect(tools(failed)[0].state).toBe("error");
  });

  it("says something even when an error carries no message", () => {
    expect(play(["error", {}]).error).toMatch(/could not complete/);
  });

  it("ignores an event it does not know and a stage it does not know", () => {
    const run = play(["tool_call", { id: 1, tool: "date", input: "" }]);
    expect(applyEvent(run, "something_new", { a: 1 })).toBe(run);
    expect(applyEvent(run, "stage", { stage: "daydreaming" })).toBe(run);
  });

  it("does not change the run it was given", () => {
    const run = newRun();
    applyEvent(run, "route", { task_type: "x", model: "m", source: "s" });
    expect(run.steps).toEqual([]);
  });
});

describe("stopRun", () => {
  it("ends a run that is still going, and leaves a finished one alone", () => {
    const running = play(["tool_call", { id: 1, tool: "date", input: "" }]);
    const stopped = stopRun(running, "Stopped.");
    expect(stopped).toMatchObject({ status: "error", error: "Stopped." });
    expect(tools(stopped)[0].state).toBe("error");
    const finished = play(["done", DONE]);
    expect(stopRun(finished, "late")).toBe(finished);
  });
});

describe("stopping a run on the server", () => {
  const RUN_ID = "a".repeat(32);

  it("learns the run's id and whether it can be stopped from the first event", () => {
    expect(play(["run", { run_id: RUN_ID, cancellable: true }])).toMatchObject({ runId: RUN_ID, cancellable: true, status: "running" });
    expect(play(["run", { run_id: RUN_ID, cancellable: false }])).toMatchObject({ runId: RUN_ID, cancellable: false });
    expect(newRun()).toMatchObject({ runId: null, cancellable: false, stopping: false });
  });

  it("ignores a run event with no id, as it does any event it cannot use", () => {
    const run = newRun();
    expect(applyEvent(run, "run", { cancellable: true })).toBe(run);
  });

  it("says it is stopping once a stop is sent, and keeps running until the server says it ended", () => {
    const run = stoppingRun(play(["run", { run_id: RUN_ID, cancellable: true }], ["tool_call", { id: 1, tool: "date", input: "" }]));
    expect(run).toMatchObject({ status: "running", stopping: true });
    expect(currentLabel(run)).toBe("Stopping after the step it is on…");
  });

  it("ends as cancelled, not as an error, and closes the tool that never got its result", () => {
    const run = play(["run", { run_id: RUN_ID, cancellable: true }], ["tool_call", { id: 1, tool: "date", input: "" }], ["cancelled", { message: "The run was stopped at your request." }]);
    expect(run).toMatchObject({ status: "cancelled", error: "The run was stopped at your request.", stopping: false, result: null });
    expect(tools(run)[0].state).toBe("error");
    expect(summaryLine(run, 3)).toBe("Stopped after 3.0s · used 1 tool");
  });

  it("leaves an answer that arrived before the stop took effect as the answer", () => {
    const answered = play(["done", DONE]);
    expect(stoppingRun(answered)).toBe(answered);
    expect(applyEvent(stoppingRun(play(["run", { run_id: RUN_ID, cancellable: true }])), "done", DONE as unknown as Record<string, unknown>).status).toBe("done");
  });
});

describe("currentLabel", () => {
  it("says what the latest step is", () => {
    expect(currentLabel(newRun())).toBe("Starting…");
    expect(currentLabel(play(["stage", { stage: "choosing_tool" }]))).toBe("Choosing a tool…");
    expect(currentLabel(play(["stage", { stage: "answering" }]))).toBe("Writing the answer…");
    expect(currentLabel(play(["tool_call", { id: 1, tool: "calculator", input: "1" }]))).toBe("Using calculator…");
    expect(currentLabel(play(["tool_call", { id: 1, tool: "calculator", input: "1" }], ["tool_result", { id: 1, ok: true, output: "1" }]))).toBe("Thinking…");
    expect(currentLabel(play(["handoff", { source: "a", target: "billing", note: "" }]))).toBe("Handing over to billing…");
    expect(currentLabel(play(["agent", { agent: "front", version: 1 }]))).toBe("front is working…");
    expect(currentLabel(play(["route", { task_type: "x", model: "m", source: "s" }]))).toBe("Working…");
  });
});

describe("summaryLine", () => {
  it("counts the tools and gives the time", () => {
    const two = play(["tool_call", { id: 1, tool: "a", input: "" }], ["tool_call", { id: 2, tool: "b", input: "" }], ["done", DONE]);
    expect(summaryLine(two, 4.84)).toBe("Worked in 4.8s · used 2 tools");
    const one = play(["tool_call", { id: 1, tool: "a", input: "" }], ["done", DONE]);
    expect(summaryLine(one, 12.4)).toBe("Worked in 12s · used 1 tool");
    expect(summaryLine(play(["done", DONE]), 1.2)).toBe("Answered in 1.2s");
    expect(summaryLine(play(["tool_call", { id: 1, tool: "a", input: "" }], ["error", { message: "x" }]), 3)).toBe("Stopped after 3.0s · used 1 tool");
  });
});

describe("refusalMessage", () => {
  it("reads a plain detail", () => {
    expect(refusalMessage({ detail: "Too many agent runs are streaming right now." }, "fallback")).toBe("Too many agent runs are streaming right now.");
  });

  it("reads the guardrails' message and explanation together, which is where help for a person in crisis is", () => {
    const detail = { blocked: true, reason: "unsafe_content", message: "I'm really sorry you're going through this.", explanation: "" };
    expect(refusalMessage({ detail }, "fallback")).toBe("I'm really sorry you're going through this.");
    expect(refusalMessage({ detail: { ...detail, message: "I can't help with that request.", explanation: "This assistant is set up not to discuss terrorism." } }, "fallback")).toBe("I can't help with that request. This assistant is set up not to discuss terrorism.");
  });

  it("falls back for anything else", () => {
    expect(refusalMessage(null, "fallback")).toBe("fallback");
    expect(refusalMessage("text", "fallback")).toBe("fallback");
    expect(refusalMessage({ detail: [{ msg: "x" }] }, "fallback")).toBe("fallback");
    expect(refusalMessage({ detail: {} }, "fallback")).toBe("fallback");
  });
});

describe("HITL approval events", () => {
  const PENDING = {
    thread_id: "thread-1",
    workflow_kind: "agent" as const,
    agent: "agent",
    tool: "web_search",
    tool_input: "python 3.13",
    proposed_action: "web_search: python 3.13",
    question: "Approve running tool 'web_search'?",
    risk_level: "medium",
    risk_explanation: "external tool",
    allowed_decisions: ["approve", "reject", "edit"]
  };

  it("moves to awaiting_approval on approval_required and keeps it across done", () => {
    const paused = play(
      ["approval_required", PENDING],
      ["done", { ...DONE, status: "awaiting_approval", thread_id: "thread-1", pending_approval: PENDING }]
    );
    expect(paused.status).toBe("awaiting_approval");
    expect(paused.pendingApproval?.tool).toBe("web_search");
    expect(paused.steps.filter((s) => s.kind === "approval")).toHaveLength(1);
    expect(currentLabel(paused)).toBe("Waiting for approval to use web_search…");
    expect(summaryLine(paused, 2)).toBe("Waiting for approval after 2.0s");
  });

  it("resolves an inline approval into done, or chains another approval", () => {
    const paused = play(["approval_required", PENDING]);
    const finished = resolveApproval(paused, { thread_id: "thread-1", status: "completed", final_answer: "Python 3.13", replayed: false }, "approve");
    expect(finished.status).toBe("done");
    expect(finished.pendingApproval).toBeNull();
    expect(finished.result?.final_answer).toBe("Python 3.13");
    expect(finished.steps[0]).toMatchObject({ kind: "approval", state: "approved" });

    const nextPending = { ...PENDING, proposed_action: "web_search: next", tool_input: "next" };
    const chained = resolveApproval(paused, { thread_id: "thread-1", status: "awaiting_approval", final_answer: "", replayed: false, pending_approval: nextPending }, "edit");
    expect(chained.status).toBe("awaiting_approval");
    expect(chained.pendingApproval?.tool_input).toBe("next");
    expect(chained.steps).toMatchObject([{ state: "edited" }, { state: "waiting", tool_input: "next" }]);

    const rejected = resolveApproval(
      paused,
      { thread_id: "thread-1", status: "rejected", final_answer: "Action rejected: nope", replayed: false, total_tokens: 12, conversation_id: "c".repeat(32), message_seq: 4 },
      "reject"
    );
    expect(rejected.result?.status).toBe("rejected");
    expect(rejected.result?.total_tokens).toBe(12);
    expect(rejected.result?.conversation_id).toBe("c".repeat(32));
    expect(rejected.result?.message_seq).toBe(4);
  });
});
