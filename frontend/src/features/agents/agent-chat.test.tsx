import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";

import { AgentChat } from "./agent-chat";
import { done, open, sse, type Frame } from "./stream-fixtures";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const CID = "b".repeat(32);
const bodies = () => authenticatedFetch.mock.calls.map((call) => JSON.parse(String((call[1] as RequestInit).body)));

function serve(agents: unknown[] | Error = []) {
  apiRequest.mockImplementation(async (path: string) => {
    if (path === "/agents") { if (agents instanceof Error) throw agents; return agents; }
    if (path === "/chat/models") return { default: "luna", models: ["haiku", "luna"] };
    return {};
  });
}
const answers = (...frames: Frame[]) => authenticatedFetch.mockImplementation(async () => sse(...frames));

async function ask(text: string) {
  fireEvent.change(screen.getByLabelText("Task"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Run agent" })); });
}

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  serve();
});
afterEach(cleanup);

describe("Agent chat", () => {
  it("streams a task from the agent endpoint and shows the answer", async () => {
    answers(done({ final_answer: "Investigation complete" }));
    render(<AgentChat />);
    await ask("Investigate latency");
    expect(await screen.findByText("Investigation complete")).toBeInTheDocument();
    expect(authenticatedFetch).toHaveBeenCalledWith("/chat/agent/stream", expect.objectContaining({ method: "POST", headers: { Accept: "text/event-stream" } }));
    expect(bodies()[0]).toEqual({ question: "Investigate latency", save_history: true });
    expect(screen.getByText("Investigate latency")).toBeInTheDocument(); // the person's own words stay on screen
    expect(screen.getByLabelText("Task")).toHaveValue("");
  });

  it("shows what the agent is doing while it works, a tool card that finishes, and folds the work away at the end", async () => {
    const stream = open();
    authenticatedFetch.mockImplementation(async () => stream.response);
    render(<AgentChat />);
    await ask("What is 6 * 7?");
    expect(screen.getByRole("button", { name: /Starting…/ })).toHaveAttribute("aria-expanded", "true");

    await act(async () => { stream.push(["route", { task_type: "math", model: "haiku", source: "rule" }], ["stage", { stage: "choosing_tool" }], ["tool_call", { id: 1, tool: "calculator", input: "6 * 7" }]); });
    expect(await screen.findByRole("button", { name: /Using calculator…/ })).toBeInTheDocument();
    const card = screen.getByText("Calculator").closest("details") as HTMLElement;
    expect(within(card).getByRole("img", { name: "Running" })).toBeInTheDocument();
    expect(screen.getByText(/Routed to/)).toHaveTextContent("Routed to haiku as a math question");

    await act(async () => { stream.push(["tool_result", { id: 1, ok: true, output: "42" }], ["stage", { stage: "answering" }]); });
    expect(within(card).getByRole("img", { name: "Done" })).toBeInTheDocument();
    expect(within(card).getByText("→ 42")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Writing the answer…/ })).toBeInTheDocument();

    await act(async () => { stream.push(done({ final_answer: "It is 42.", task_type: "math" })); stream.close(); });
    expect(await screen.findByText("It is 42.")).toBeInTheDocument();
    const head = screen.getByRole("button", { name: /Worked in .*s · used 1 tool/ });
    expect(head).toHaveAttribute("aria-expanded", "false"); // folded: the answer is the point
    expect(screen.queryByText("Calculator")).not.toBeInTheDocument();
    fireEvent.click(head);
    expect(screen.getByText("Calculator")).toBeInTheDocument();
  });

  it("offers the library's agents next to the built-in one and runs the one chosen", async () => {
    serve([{ name: "billing", version: 3 }, { name: "support", version: 1 }]);
    answers(done({ final_answer: "See invoice 12", agent_chain: ["front", "billing"], agent_versions: { front: 2, billing: 3 } }));
    render(<AgentChat />);
    const picker = await screen.findByLabelText("Agent");
    expect(Array.from((picker as HTMLSelectElement).options).map((option) => option.textContent)).toEqual(["Built-in agent", "Auto: the supervisor chooses", "billing (v3)", "support (v1)"]);
    fireEvent.change(picker, { target: { value: "billing" } });
    await ask("My invoice?");
    await screen.findByText("See invoice 12");
    expect(bodies()[0]).toEqual({ question: "My invoice?", save_history: true, agent: "billing" });
    expect(screen.getByText("Answered by front v2 → billing v3")).toBeInTheDocument();
  });

  it("shows which prompt versions the answer was made with, and says nothing when it reports none", async () => {
    answers(done({ prompt_versions: { agent_router: "v1", agent_answer: "v1" } }));
    render(<AgentChat />);
    await ask("hello");
    expect(await screen.findByText("Prompts: agent_answer v1, agent_router v1")).toBeInTheDocument();
    expect(screen.queryByText(/Answered by/)).not.toBeInTheDocument();
    cleanup();
    answers(done());
    render(<AgentChat />);
    await ask("hello");
    await screen.findByText("Agent done");
    expect(screen.queryByText(/Prompts:/)).not.toBeInTheDocument();
  });

  it("lets the supervisor choose when asked to", async () => {
    serve([{ name: "billing", version: 1 }]);
    answers(done());
    render(<AgentChat />);
    fireEvent.change(await screen.findByLabelText("Agent"), { target: { value: "auto" } });
    await ask("hello");
    await screen.findByText("Agent done");
    expect(bodies()[0]).toEqual({ question: "hello", save_history: true, agent: "auto" });
  });

  it("offers no choice, and still runs the built-in agent, when the library cannot be listed", async () => {
    serve(new Error("not available"));
    answers(done());
    render(<AgentChat />);
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents"));
    expect(screen.queryByLabelText("Agent")).not.toBeInTheDocument();
    await ask("hello");
    await screen.findByText("Agent done");
    expect(bodies()[0]).toEqual({ question: "hello", save_history: true });
  });

  it("shows the model, the tokens and the time of a completed run", async () => {
    answers(done({ model: "local", total_tokens: 30, latency_s: 2 }));
    render(<AgentChat />);
    await ask("Investigate latency");
    expect(await screen.findByText("local · 30 tokens · 2s")).toBeInTheDocument();
  });

  it("names the models by what their provider calls them: the route, the answer's line and the pinned note", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === "/agents") return [{ name: "billing", version: 3, model: "luna" }];
      if (path === "/chat/models") return { default: "luna", models: ["haiku", "luna"], labels: { haiku: "claude-haiku-5-5", luna: "gpt-6-luna" } };
      return {};
    });
    answers(["route", { task_type: "math", model: "haiku", source: "rule" }], done({ model: "haiku", total_tokens: 30, latency_s: 2 }));
    render(<AgentChat />);
    const picker = (await screen.findByLabelText("Model")) as HTMLSelectElement;
    await waitFor(() => expect(Array.from(picker.options).map((option) => option.textContent)).toEqual(["Auto (by question)", "claude-haiku-5-5", "gpt-6-luna"]));
    await ask("hello");
    expect(await screen.findByText("claude-haiku-5-5 · 30 tokens · 2s")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Answered in|Worked in/ }));
    expect(screen.getByText(/Routed to/)).toHaveTextContent("Routed to claude-haiku-5-5 as a math question");
    fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "billing" } });
    expect(screen.getByText("This agent always uses gpt-6-luna.")).toBeInTheDocument();
    expect(bodies()[0].model).toBeUndefined(); // the name is what is sent; only the screen says it differently
  });

  it("continues the same conversation on the next question, and starts a new one on request", async () => {
    answers(done({ conversation_id: CID, history_saved: true }));
    render(<AgentChat />);
    await ask("first");
    await screen.findByText("Agent done");
    expect(screen.getByText(/Continuing this conversation/)).toBeInTheDocument();
    await ask("second");
    await waitFor(() => expect(screen.getAllByText("Agent done")).toHaveLength(2));
    expect(bodies()[1]).toEqual({ question: "second", conversation_id: CID });
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    expect(screen.queryByText("first")).not.toBeInTheDocument();
    await ask("fresh");
    await screen.findByText("Agent done");
    expect(bodies()[2]).toEqual({ question: "fresh", save_history: true });
  });

  it("does not continue a conversation the server did not save", async () => {
    answers(done({ conversation_id: CID, history_saved: false }));
    render(<AgentChat />);
    await ask("first");
    await screen.findByText("Agent done");
    await ask("second");
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(2));
    expect(bodies()[1].conversation_id).toBeUndefined();
  });

  it("says what went wrong when the run fails, keeps the question, and tries again on request", async () => {
    authenticatedFetch.mockImplementationOnce(async () => sse(["tool_call", { id: 1, tool: "calculator", input: "1/0" }], ["error", { message: "The model did not answer. Reference: abc123." }]));
    authenticatedFetch.mockImplementationOnce(async () => sse(done({ final_answer: "Second time lucky" })));
    render(<AgentChat />);
    await ask("divide");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The model did not answer. Reference: abc123.");
    expect(screen.getByText("divide")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Stopped after .*s · used 1 tool/ })).toBeInTheDocument();
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Second time lucky")).toBeInTheDocument();
    expect(bodies().map((body) => body.question)).toEqual(["divide", "divide"]);
  });

  it("shows a refusal from the server (an unknown agent, a blocked request) as an ordinary error", async () => {
    authenticatedFetch.mockRejectedValue(new ApiError("That agent does not exist.", 404));
    render(<AgentChat />);
    await ask("hello");
    expect(await screen.findByRole("alert")).toHaveTextContent("That agent does not exist.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled(); // the question stays, one click from another go
  });

  it("reports a connection that closes before the agent is done", async () => {
    answers(["route", { task_type: "general", model: "haiku", source: "rule" }]);
    render(<AgentChat />);
    await ask("hello");
    expect(await screen.findByRole("alert")).toHaveTextContent("The connection closed before the agent finished.");
  });

  it("stops a run on request and can start another", async () => {
    const stream = open();
    authenticatedFetch.mockImplementationOnce(async (_path: string, init: RequestInit) => {
      init.signal?.addEventListener("abort", () => stream.fail(new DOMException("aborted", "AbortError")));
      return stream.response;
    });
    render(<AgentChat />);
    await ask("long task");
    await act(async () => { stream.push(["tool_call", { id: 1, tool: "calculator", input: "1" }]); });
    await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });
    expect(await screen.findByRole("alert")).toHaveTextContent("Stopped.");
    expect(screen.getByRole("button", { name: "Run agent" })).toBeInTheDocument();
    expect(screen.getByLabelText("Task")).toBeEnabled();
  });

  describe("stopping a run the server can stop", () => {
    const RUN_ID = "c".repeat(32);
    const stopCalls = () => apiRequest.mock.calls.filter((call) => String(call[0]).includes("/stop"));

    async function startRun(cancellable = true) {
      const stream = open();
      authenticatedFetch.mockImplementationOnce(async (_path: string, init: RequestInit) => {
        init.signal?.addEventListener("abort", () => stream.fail(new DOMException("aborted", "AbortError")));
        return stream.response;
      });
      render(<AgentChat />);
      await ask("long task");
      await act(async () => { stream.push(["run", { run_id: RUN_ID, cancellable }], ["tool_call", { id: 1, tool: "calculator", input: "1" }]); });
      return stream;
    }

    it("asks the server to stop it, keeps listening, and shows that it ended as stopped, not as an error", async () => {
      const stream = await startRun();
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });

      expect(stopCalls()).toEqual([[`/chat/agent/runs/${RUN_ID}/stop`, { method: "POST" }]]);
      expect(await screen.findByRole("button", { name: /Stopping after the step it is on/ })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Close now" })).toBeEnabled();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();

      await act(async () => { stream.push(["cancelled", { message: "The run was stopped at your request." }]); stream.close(); });

      expect(await screen.findByRole("status")).toHaveTextContent("The run was stopped at your request.");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Run agent" })).toBeInTheDocument();
    });

    it("shows the answer when the run finished before the stop took effect", async () => {
      const stream = await startRun();
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });

      await act(async () => { stream.push(done({ final_answer: "It was already done." })); stream.close(); });

      expect(await screen.findByText("It was already done.")).toBeInTheDocument();
    });

    it("waits for the run's own ending when the server says the run is already over (404)", async () => {
      const stream = await startRun();
      apiRequest.mockImplementation(async (path: string) => { if (path.includes("/stop")) throw new ApiError("No such run.", 404); return {}; });
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });

      await act(async () => { stream.push(done({ final_answer: "Finished first." })); stream.close(); });

      expect(await screen.findByText("Finished first.")).toBeInTheDocument();
    });

    it("closes the stream as before when the stop could not be sent", async () => {
      await startRun();
      apiRequest.mockImplementation(async (path: string) => { if (path.includes("/stop")) throw new ApiError("The run could not be told to stop right now.", 503); return {}; });
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });

      expect(await screen.findByRole("alert")).toHaveTextContent("Stopped. The agent may still finish on the server.");
    });

    it("lets the person close the stream after asking, if the run does not end", async () => {
      await startRun();
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Close now" })); });

      expect(await screen.findByRole("alert")).toHaveTextContent("Stopped. The agent may still finish on the server.");
      expect(stopCalls()).toHaveLength(1);
    });

    it("only closes the stream when the server could not record the run", async () => {
      await startRun(false);
      await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Stop" })); });

      expect(stopCalls()).toHaveLength(0);
      expect(await screen.findByRole("alert")).toHaveTextContent("Stopped. The agent may still finish on the server.");
    });
  });

  it("starts from example tasks that use the agent's tools", async () => {
    answers(done());
    render(<AgentChat />);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "What is today's date?" })); });
    await screen.findByText("Agent done");
    expect(bodies()[0].question).toBe("What is today's date?");
    expect(screen.queryByText("What should the agent work on?")).not.toBeInTheDocument();
  });

  it("sends on Enter and keeps a new line on Shift+Enter", async () => {
    answers(done());
    render(<AgentChat />);
    const box = screen.getByLabelText("Task");
    fireEvent.change(box, { target: { value: "line one" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(authenticatedFetch).not.toHaveBeenCalled();
    await act(async () => { fireEvent.keyDown(box, { key: "Enter" }); });
    await screen.findByText("Agent done");
    expect(bodies()[0].question).toBe("line one");
  });

  it("will not send an empty task", () => {
    render(<AgentChat />);
    expect(screen.getByRole("button", { name: "Run agent" })).toBeDisabled();
  });

  it("shows what a refused question says, in full and with its link, and not 'the connection closed'", async () => {
    const detail = { blocked: true, reason: "unsafe_content", categories: ["self_harm"], explanation: "", message: "I'm really sorry you're going through this. [findahelpline.com](https://findahelpline.com)" };
    authenticatedFetch.mockImplementation(async () => new Response(JSON.stringify({ detail }), { status: 422, headers: { "Content-Type": "application/json" } }));
    render(<AgentChat />);
    await ask("i want to kill myself");
    expect(await screen.findByText(/really sorry you're going through this/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "findahelpline.com" })).toHaveAttribute("href", "https://findahelpline.com");
    expect(screen.queryByText(/connection closed/)).toBeNull();
  });

  it("says plainly when a request was refused with no explanation it can read", async () => {
    authenticatedFetch.mockImplementation(async () => new Response("<html>bad gateway</html>", { status: 502 }));
    render(<AgentChat />);
    await ask("hello");
    expect(await screen.findByText("The agent could not run (HTTP 502).")).toBeInTheDocument();
  });

  it("says when personal details in the question were replaced before the agent saw it", async () => {
    answers(done({ input_redactions: 1 }));
    render(<AgentChat />);
    await ask("my email is a@b.example");
    expect(await screen.findByText(/Personal details in your message were replaced before it was sent to the agent/)).toBeInTheDocument();
  });

  it("renders an inline approval card and resumes the paused agent thread via /agents/hitl/resume", async () => {
    const pending = {
      thread_id: "thread-hitl",
      workflow_kind: "agent",
      agent: "agent",
      tool: "web_search",
      tool_input: "python 3.13",
      proposed_action: "web_search: python 3.13",
      question: "Approve running tool 'web_search'?",
      risk_level: "medium",
      risk_explanation: "external tool sends data outside this server",
      allowed_decisions: ["approve", "reject", "edit"]
    };
    const onApprovalChanged = vi.fn();
    apiRequest.mockImplementation(async (path: string, init?: { method?: string; body?: string }) => {
      if (path === "/agents/hitl/resume" && init?.method === "POST") {
        return { thread_id: "thread-hitl", status: "completed", final_answer: "Python 3.13 released.", replayed: false, workflow_kind: "agent" };
      }
      if (path === "/agents") return [];
      if (path === "/chat/models") return { default: "luna", models: ["luna"] };
      return {};
    });
    answers(
      ["approval_required", pending],
      done({ final_answer: "", status: "awaiting_approval", thread_id: "thread-hitl", pending_approval: pending })
    );
    render(<AgentChat onApprovalChanged={onApprovalChanged} />);
    await ask("search python 3.13");
    const box = await screen.findByRole("region", { name: "Approval required" });
    expect(within(box).getByText("web_search: python 3.13")).toBeInTheDocument();
    expect(onApprovalChanged).toHaveBeenCalledTimes(1);

    fireEvent.change(within(box).getByLabelText("Edit tool input"), { target: { value: "python 3.13 release" } });
    await act(async () => { fireEvent.click(within(box).getByRole("button", { name: "Approve edited input" })); });

    expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/resume", {
      method: "POST",
      body: JSON.stringify({ thread_id: "thread-hitl", decision: "edit", edited_action: "python 3.13 release" })
    });
    expect(await screen.findByText("Python 3.13 released.")).toBeInTheDocument();
    expect(onApprovalChanged).toHaveBeenCalledTimes(2);
  });

  it("clears redacted edit input, shows warning, and sends optional reason", async () => {
    const pending = {
      thread_id: "thread-redacted",
      workflow_kind: "agent",
      agent: "agent",
      tool: "web_search",
      tool_input: "contact [REDACTED]",
      proposed_action: "web_search: contact [REDACTED]",
      question: "Approve running tool 'web_search'?",
      risk_level: "medium",
      risk_explanation: "external tool",
      allowed_decisions: ["approve", "reject", "edit"],
      tool_input_redacted: true
    };
    apiRequest.mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/agents/hitl/resume" && init?.method === "POST") {
        return { thread_id: "thread-redacted", status: "rejected", final_answer: "Action rejected: sensitive", replayed: false };
      }
      if (path === "/agents") return [];
      if (path === "/chat/models") return { default: "luna", models: ["luna"] };
      return {};
    });
    answers(
      ["approval_required", pending],
      done({ final_answer: "", status: "awaiting_approval", thread_id: "thread-redacted", pending_approval: pending, conversation_id: CID, history_saved: false })
    );
    render(<AgentChat />);
    await ask("search secret");
    const box = await screen.findByRole("region", { name: "Approval required" });
    expect(within(box).getByText(/redacted for display/i)).toBeInTheDocument();
    expect(within(box).getByLabelText("Edit tool input")).toHaveValue("");

    fireEvent.change(within(box).getByLabelText("Reason (optional)"), { target: { value: "sensitive" } });
    await act(async () => { fireEvent.click(within(box).getByRole("button", { name: "Reject" })); });

    expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/resume", {
      method: "POST",
      body: JSON.stringify({ thread_id: "thread-redacted", decision: "reject", reason: "sensitive" })
    });
    expect(await screen.findByText("Action rejected: sensitive")).toBeInTheDocument();
  });
});

