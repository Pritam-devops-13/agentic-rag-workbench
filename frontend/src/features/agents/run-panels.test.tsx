import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HitlPanel } from "./run-panels";
const apiRequest = vi.fn();
vi.mock("@/lib/api", () => ({ apiRequest: (...args: unknown[]) => apiRequest(...args) }));
afterEach(() => { cleanup(); apiRequest.mockReset(); });

// The agent screen has its own tests (agent-chat.test.tsx); this file is the human-approval run.
describe("Human approval run", () => {
  it("proposes an approval action and sends a rejection", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path.endsWith("propose")) return { thread_id: "new-thread", status: "awaiting_approval", risk_level: "high", proposed_action: "Deploy", allowed_decisions: ["approve", "reject", "edit"] };
      if (path.includes("history")) return { checkpoints: [] };
      return { status: "rejected", final_answer: "Action rejected" };
    });
    render(<HitlPanel />);
    fireEvent.change(screen.getByLabelText("Action or request"), { target: { value: "Deploy" } });
    fireEvent.click(screen.getByRole("button", { name: "Propose action" }));
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/hitl/resume", { method: "POST", body: JSON.stringify({ thread_id: "new-thread", decision: "reject" }) }));
    await screen.findByText("Action rejected");
  });
});
