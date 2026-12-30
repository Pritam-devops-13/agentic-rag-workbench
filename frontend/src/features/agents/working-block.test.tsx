import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { applyEvent, newRun, type AgentRun } from "@/lib/agent-stream";

import { ToolCard, WorkingBlock } from "./working-block";

afterEach(cleanup);
const play = (...events: Array<[string, Record<string, unknown>]>): AgentRun => events.reduce((run, [event, data]) => applyEvent(run, event, data), newRun());
const DONE = { agent: "agent", final_answer: "ok", trace: ["step one", "step two"], model: "m", total_tokens: 1 };

describe("ToolCard", () => {
  const card = (events: Array<[string, Record<string, unknown>]>) => {
    const run = play(["tool_call", { id: 1, tool: "calculator", input: "6 * 7" }], ...events);
    render(<ToolCard step={run.steps[0] as Extract<AgentRun["steps"][number], { kind: "tool" }>} />);
  };

  it("names the tool in words and shows its input while it runs", () => {
    card([]);
    expect(screen.getByText("Calculator")).toBeInTheDocument();
    expect(screen.getByText("6 * 7", { selector: "summary code" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Running" })).toBeInTheDocument();
  });

  it("shows the result beside the input when it is done, and in full when opened", () => {
    card([["tool_result", { id: 1, ok: true, output: "42" }]]);
    expect(screen.getByRole("img", { name: "Done" })).toBeInTheDocument();
    expect(screen.getByText("→ 42")).toBeInTheDocument();
    const body = within(document.querySelector(".tool-card__body") as HTMLElement);
    expect(body.getByText("Input")).toBeInTheDocument();
    expect(body.getByText("Result")).toBeInTheDocument();
    expect(body.getByText("42")).toBeInTheDocument();
  });

  it("says plainly that a tool failed, and what it said", () => {
    card([["tool_result", { id: 1, ok: false, output: "tool error: boom" }]]);
    expect(screen.getByRole("img", { name: "Failed" })).toBeInTheDocument();
    expect(screen.getByText("Error")).toBeInTheDocument();
    expect(screen.getByText("tool error: boom")).toBeInTheDocument();
    expect(screen.queryByText(/^→/)).not.toBeInTheDocument(); // an error is not shown as if it were a result
  });

  it("shortens a long input in the line and keeps all of it inside", () => {
    const long = "x".repeat(80);
    const run = play(["tool_call", { id: 1, tool: "lookup", input: long }]);
    render(<ToolCard step={run.steps[0] as never} />);
    expect(screen.getByText(`${"x".repeat(48)}…`, { selector: "summary code" })).toBeInTheDocument();
    expect(screen.getByText(long, { selector: "pre" })).toBeInTheDocument();
  });

  it("falls back to the tool's own name for a tool it has no title for", () => {
    const run = play(["tool_call", { id: 1, tool: "web_fetch", input: "" }]);
    render(<ToolCard step={run.steps[0] as never} />);
    expect(screen.getByText("web_fetch")).toBeInTheDocument();
    expect(screen.getByText("(none)")).toBeInTheDocument();
  });
});

describe("WorkingBlock", () => {
  it("is open and says what is happening, with the time, while the run goes on", () => {
    render(<WorkingBlock run={play(["tool_call", { id: 1, tool: "calculator", input: "1" }])} seconds={1.26} />);
    const head = screen.getByRole("button", { name: /Using calculator…/ });
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(head).toHaveTextContent("1.3s");
    expect(screen.getByRole("list", { name: "What the agent did" })).toBeInTheDocument();
  });

  it("starts a run with no steps on a short wait, not an empty box", () => {
    render(<WorkingBlock run={newRun()} seconds={0} />);
    expect(screen.getByText("Getting started…")).toBeInTheDocument();
  });

  it("folds into one line when the run is done, and opens on request", () => {
    const run = play(["route", { task_type: "math", model: "haiku", source: "rule" }], ["tool_call", { id: 1, tool: "calculator", input: "1" }], ["tool_result", { id: 1, ok: true, output: "1" }], ["done", DONE]);
    render(<WorkingBlock run={run} seconds={2.5} />);
    const head = screen.getByRole("button", { name: "Worked in 2.5s · used 1 tool" });
    expect(head).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(head);
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Routed to", { exact: false })).toHaveTextContent("Routed to haiku as a math question");
    expect(screen.getByText("Full trace · 2 steps")).toBeInTheDocument();
    expect(screen.getByText("step two")).toBeInTheDocument();
  });

  it("keeps a person's own choice: closed while running stays closed when the run ends", () => {
    const running = play(["tool_call", { id: 1, tool: "date", input: "" }]);
    const { rerender } = render(<WorkingBlock run={running} seconds={1} />);
    fireEvent.click(screen.getByRole("button", { name: /Using date…/ }));
    rerender(<WorkingBlock run={play(["tool_call", { id: 1, tool: "date", input: "" }], ["done", DONE])} seconds={1} />);
    expect(screen.getByRole("button", { name: /Worked in/ })).toHaveAttribute("aria-expanded", "false");
  });

  it("says no tool was needed when the agent just answered", () => {
    render(<WorkingBlock run={play(["done", { ...DONE, trace: [] }])} seconds={0.8} />);
    const head = screen.getByRole("button", { name: "Answered in 0.8s" });
    fireEvent.click(head);
    expect(screen.getByText("No tools were needed.")).toBeInTheDocument();
    expect(screen.queryByText(/Full trace/)).not.toBeInTheDocument();
  });

  it("shows which agent took the question and each hand-over", () => {
    const run = play(["agent", { agent: "front", version: 2 }], ["handoff", { source: "front", target: "billing", note: "an invoice question" }], ["agent", { agent: "billing", version: 3 }]);
    render(<WorkingBlock run={run} seconds={1} />);
    const list = within(screen.getByRole("list", { name: "What the agent did" }));
    expect(list.getAllByRole("listitem")).toHaveLength(3);
    expect(list.getByText(/handed over to/)).toHaveTextContent("front handed over to billing“an invoice question”");
    expect(list.getAllByText(/took it/, { selector: "li" }).map((item) => item.textContent)).toEqual(["Agent front v2 took it", "Agent billing v3 took it"]);
  });

  it("marks a run that failed", () => {
    render(<WorkingBlock run={play(["error", { message: "boom" }])} seconds={3} />);
    expect(screen.getByRole("button", { name: "Stopped after 3.0s" })).toBeInTheDocument();
  });

  it("stays open and shows an approval step while waiting for approval", () => {
    const run = play(["approval_required", { thread_id: "t1", agent: "agent", tool: "web_search", tool_input: "news", risk_level: "medium", proposed_action: "web_search: news", question: "Approve?" }]);
    render(<WorkingBlock run={run} seconds={1.5} />);
    const head = screen.getByRole("button", { name: /Waiting for approval to use web_search/ });
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Approval for/)).toHaveTextContent("Approval for Search the web (medium risk) · waiting for approval");
  });
});
