import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AgentsPage from "./agents-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (original) => ({ ...(await original<typeof import("@/lib/api")>()), apiRequest: (...args: unknown[]) => apiRequest(...args) }));
const thread = { thread_id: "t1", request: "Deploy the service", proposed_action: "Deploy staging", status: "awaiting_approval", risk_level: "high", result: null, updated_at: "2026-10-30T10:00:00Z", days_left: 7 };
beforeEach(() => {
  apiRequest.mockReset();
  apiRequest.mockImplementation(async (path: string) => {
    if (path.startsWith("/agents/hitl/threads/page?")) return { items: [thread], next_cursor: null, has_more: false };
    if (path === "/agents/hitl/threads/t1") return { thread, events: [] };
    if (path.startsWith("/agents/hitl/history")) return { thread_id: "t1", checkpoints: [{ step: 1, checkpoint_id: "cp1", next: ["execute"], status: "awaiting_approval" }] };
    return { thread_id: "t1", status: "completed", final_answer: "Done" };
  });
});
afterEach(cleanup);

describe("Agents workspace", () => {
  it("links to the agent library, with the runs view current", async () => {
    render(<AgentsPage />);
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Agent library" })).toHaveAttribute("href", "/app/agents/library");
    expect(screen.getByRole("link", { name: "Agent library" })).not.toHaveAttribute("aria-current");
    await screen.findByRole("button", { name: /Deploy the service/ });
  });

  it("opens a real thread and submits an edited approval", async () => {
    render(<AgentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Deploy the service/ }));
    fireEvent.change(await screen.findByLabelText("Edit action"), { target: { value: "Deploy only staging" } });
    fireEvent.click(screen.getByRole("button", { name: "Approve edited action" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/resume", { method: "POST", body: JSON.stringify({ thread_id: "t1", decision: "edit", edited_action: "Deploy only staging" }) }));
    await screen.findByText("Run completed.");
  });
  it("does not delete a run until it is confirmed, and Keep it changes nothing", async () => {
    render(<AgentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Deploy the service/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete run" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("proposed action is never executed");
    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(apiRequest).not.toHaveBeenCalledWith("/agents/hitl/threads/t1", expect.objectContaining({ method: "DELETE" }));
  });
  it("deletes a confirmed run, returns to a new run and reloads the list", async () => {
    render(<AgentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Deploy the service/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete run" }));
    const pagesBefore = apiRequest.mock.calls.filter(([path]) => String(path).startsWith("/agents/hitl/threads/page?")).length;
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete run" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/threads/t1", { method: "DELETE" }));
    await screen.findByRole("group", { name: "Run type" });
    await waitFor(() => expect(apiRequest.mock.calls.filter(([path]) => String(path).startsWith("/agents/hitl/threads/page?")).length).toBeGreaterThan(pagesBefore));
  });
  it("keeps the run open and says why when it cannot be deleted", async () => {
    render(<AgentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Deploy the service/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete run" }));
    apiRequest.mockImplementation(async (path: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") throw new Error("The run could not be deleted. Try again shortly.");
      if (path === "/agents/hitl/threads/t1") return { thread, events: [] };
      return { thread_id: "t1", checkpoints: [] };
    });
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete run" }));
    await screen.findByText("The run could not be deleted. Try again shortly.");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByRole("heading", { name: "Deploy the service" })).toBeInTheDocument();
  });
  it("rewinds the selected server checkpoint", async () => {
    render(<AgentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Deploy the service/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Step 1/ }));
    fireEvent.click(screen.getByRole("button", { name: "Rewind & fork from here" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/rewind", { method: "POST", body: JSON.stringify({ thread_id: "t1", checkpoint_id: "cp1" }) }));
  });
  it("shows each run with a coloured status chip and how long ago it changed, with the full time on hover", async () => {
    const recent = new Date(Date.now() - 2 * 3_600_000).toISOString();
    apiRequest.mockImplementation(async (path: string) => {
      if (path.startsWith("/agents/hitl/threads/page?")) return { items: [
        { ...thread, thread_id: "a", request: "Needs a look", status: "awaiting_approval", updated_at: recent },
        { ...thread, thread_id: "b", request: "Old one", status: "expired", updated_at: "2026-10-01T10:00:00Z" },
        { ...thread, thread_id: "c", request: "Turned down", status: "rejected" },
        { ...thread, thread_id: "d", request: "Went through", status: "approved" }
      ], next_cursor: null, has_more: false };
      return undefined;
    });
    render(<AgentsPage />);
    const rail = await screen.findByRole("complementary", { name: "Agent runs" });
    await within(rail).findByRole("button", { name: /Needs a look/ });
    expect(within(rail).getByText("Needs approval", { selector: ".run-chip" })).toHaveClass("run-chip--amber");
    expect(within(rail).getByText("Expired")).toHaveClass("run-chip--grey");
    expect(within(rail).getByText("Rejected")).toHaveClass("run-chip--red");
    expect(within(rail).getByText("Approved")).toHaveClass("run-chip--green");
    const when = within(rail).getByText("2 hours ago");
    expect(when.tagName).toBe("TIME");
    expect(when.getAttribute("title")).toMatch(/\d/);
  });

  it("counts the runs that need approval on its tab, only when there are some", async () => {
    render(<AgentsPage />);
    await screen.findByRole("button", { name: /Deploy the service/ });
    expect(screen.getByLabelText("1 waiting")).toBeInTheDocument();
    cleanup();
    apiRequest.mockImplementation(async (path: string) => path.startsWith("/agents/hitl/threads/page?") ? { items: [{ ...thread, status: "approved" }], next_cursor: null, has_more: false } : undefined);
    render(<AgentsPage />);
    await screen.findByRole("button", { name: /Deploy the service/ });
    expect(screen.queryByLabelText(/waiting/)).toBeNull();
  });

  it("says what the list is, plainly", async () => {
    render(<AgentsPage />);
    expect(screen.getByText("Approval threads from agent runs and standalone proposals. Standard answers are in Chat, under Saved.")).toBeInTheDocument();
    await screen.findByRole("button", { name: /Deploy the service/ });
  });

  it("shows workflow badge and tool input label for agent-originated approval threads", async () => {
    const agentThread = {
      ...thread,
      thread_id: "t-agent",
      workflow_kind: "supervisor",
      agent_name: "researcher",
      tool_name: "web_search",
      tool_input: "python 3.13",
      proposed_action: "web_search: python 3.13",
      risk_explanation: "external tool"
    };
    apiRequest.mockImplementation(async (path: string) => {
      if (path.startsWith("/agents/hitl/threads/page?")) return { items: [agentThread], next_cursor: null, has_more: false };
      if (path === "/agents/hitl/threads/t-agent") return { thread: agentThread, events: [] };
      if (path.startsWith("/agents/hitl/history")) return { thread_id: "t-agent", checkpoints: [] };
      return {};
    });
    render(<AgentsPage />);
    const rail = await screen.findByRole("complementary", { name: "Agent runs" });
    expect(within(rail).getByText("researcher")).toBeInTheDocument();
    fireEvent.click(within(rail).getByRole("button", { name: /Deploy the service/ }));
    expect(await screen.findByLabelText("Edit tool input")).toBeInTheDocument();
    expect(screen.getByText(/supervisor workflow \(researcher\) · tool: web_search/)).toBeInTheDocument();
  });

  it("explains an empty list and offers a new run, and says so when nothing awaits approval", async () => {
    apiRequest.mockImplementation(async (path: string) => path.startsWith("/agents/hitl/threads/page?") ? { items: [], next_cursor: null, has_more: false } : undefined);
    render(<AgentsPage />);
    expect(await screen.findByText("No approval runs yet. Start one and it appears here.")).toBeInTheDocument();
    const rail = screen.getByRole("complementary", { name: "Agent runs" });
    expect(within(rail).getAllByRole("button", { name: /New run/ }).length).toBeGreaterThan(1);
    fireEvent.click(within(rail).getByRole("button", { name: "Needs approval" }));
    expect(await screen.findByText("Nothing is waiting for approval.")).toBeInTheDocument();
  });

  it("shows a list failure without inventing runs", async () => {
    apiRequest.mockRejectedValue(new Error("Approval ledger unavailable"));
    render(<AgentsPage />);
    await screen.findByText("Approval ledger unavailable");
    expect(screen.queryByRole("button", { name: /Deploy the service/ })).toBeNull();
  });
});
