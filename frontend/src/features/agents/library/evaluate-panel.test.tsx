import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EVALUATION } from "@/lib/agent-evaluation-fixture";
import type { Job } from "@/lib/types";

import { EvaluatePanel } from "./evaluate-panel";

const job = (over: Partial<Job> = {}): Job => ({ job_id: "j1", type: "eval.agent", title: "Evaluate billing v3", state: "RUNNING", attempt: 1, max_attempts: 3, progress: { stage: "evaluating", done: 1, total: 4 }, result: null, error: null, cancel_requested: false, created_at: "", started_at: null, finished_at: null, version: 1, ...over });

afterEach(cleanup);

function panel(over: Partial<React.ComponentProps<typeof EvaluatePanel>> = {}) {
  const fns = { onStart: vi.fn(), onLoadRecent: vi.fn(async () => ["How do I pay?", "Why was I charged twice?"]), onClose: vi.fn() };
  render(<EvaluatePanel name="billing" version={3} comparedWith={2} evaluation={null} job={null} starting={false} error={null} {...fns} {...over} />);
  return fns;
}

const box = () => screen.getByLabelText(/Questions, one per line/);

describe("EvaluatePanel", () => {
  it("says what will be compared and that a lower score only warns", () => {
    panel();
    expect(screen.getByRole("heading", { name: "Evaluate v3 against the live v2" })).toBeInTheDocument();
    expect(screen.getByText(/never blocks a promotion/)).toBeInTheDocument();
    expect(screen.getByText("Version 3 has not been evaluated yet.")).toBeInTheDocument();
  });

  it("says a reason is needed instead when the server asks for a good evaluation before a version goes live", () => {
    panel({ gated: true });
    expect(screen.queryByText(/never blocks a promotion/)).toBeNull();
    expect(screen.getByText(/needs a reason, which is recorded, to be promoted anyway/)).toBeInTheDocument();
  });

  it("starts with the questions typed, one per line, without blanks or repeats", () => {
    const { onStart } = panel();
    expect(screen.getByRole("button", { name: "Evaluate" })).toBeDisabled();
    fireEvent.change(box(), { target: { value: "one\n\n two \none" } });
    expect(screen.getByText("2 questions")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Evaluate" }));
    expect(onStart).toHaveBeenCalledWith(["one", "two"]);
  });

  it("fills the box with the recent questions on request", async () => {
    panel();
    fireEvent.click(screen.getByRole("button", { name: "Load recent questions" }));
    await waitFor(() => expect(box()).toHaveValue("How do I pay?\nWhy was I charged twice?"));
  });

  it("refuses more questions than the server takes", () => {
    panel();
    fireEvent.change(box(), { target: { value: Array.from({ length: 21 }, (_, i) => `q${i}`).join("\n") } });
    expect(screen.getByText(/the most is 20/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Evaluate" })).toBeDisabled();
  });

  it("shows progress while it runs and will not start a second one", () => {
    panel({ job: job() });
    expect(screen.getByRole("status")).toHaveTextContent("Question 2 of 4");
    expect(screen.getByRole("button", { name: "Evaluating…" })).toBeDisabled();
    expect(box()).toBeDisabled();
  });

  it("shows a failure plainly, and a refused start", () => {
    panel({ job: job({ state: "FAILED", error: { message: "Agent 'billing' has no version 3." } }), error: "An evaluation of 'billing' is already running." });
    expect(screen.getByRole("status")).toHaveTextContent("Agent 'billing' has no version 3.");
    expect(screen.getByRole("alert")).toHaveTextContent("already running");
  });

  it("shows the result as figures for both versions, with the warnings and a link to the run", () => {
    panel({ evaluation: { ...EVALUATION, warnings: ["Only 3 question(s): too few to rely on the difference."], out_of_date: ["Version 4 is live now; this was compared with version 2."] } });
    const card = screen.getByRole("group", { name: "Evaluation of version 3" });
    expect(card).toHaveTextContent("Average score0.900.70");
    expect(card).toHaveTextContent("did better on 4, worse on 0, about the same on 1");
    expect(screen.getByRole("list", { name: "Warnings" })).toHaveTextContent("too few");
    expect(screen.getByRole("list", { name: "Out of date" })).toHaveTextContent("This score may no longer apply.");
    expect(screen.getByRole("link", { name: /Every answer, in MLflow/ })).toHaveAttribute("href", expect.stringMatching(/experiments\/7\/runs\/run-1$/));
  });

  it("evaluating the live version alone has no comparison", () => {
    panel({ comparedWith: null, evaluation: { ...EVALUATION, baseline_version: null, baseline: null, delta: null } });
    expect(screen.getByRole("heading", { name: "Evaluate v3" })).toBeInTheDocument();
    expect(screen.queryByText(/did better on/)).not.toBeInTheDocument();
  });

  it("closes", () => {
    const { onClose } = panel();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalled();
  });
});
