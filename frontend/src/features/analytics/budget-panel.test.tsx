import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { OrgBudget } from "@/lib/limits";

import { BudgetPanel } from "./budget-panel";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const BASE: OrgBudget = {
  limits: { monthly_budget_usd: 100, budget_mode: "hard", tokens_per_minute: 20000, allowed_models: ["haiku"] },
  status: { spent_usd: 64, percent: 64, state: "ok" },
  shares: [
    { project_id: "p1", name: "Finance", share_usd: 30, spent_usd: 24, percent: 80, state: "warning" },
    { project_id: "p2", name: "Legal", share_usd: null, spent_usd: 0, percent: null, state: "none" },
    { project_id: null, name: null, share_usd: null, spent_usd: 40, percent: null, state: "none" }
  ],
  allocated_usd: 30, effective_models: ["haiku"], unallocated_usd: 70, over_allocated: false,
  audit: [{ id: 6, at: "2026-11-05T08:00:00Z", actor_id: "user_admin", actor_role: "admin", about: "workspace", workspace_id: "p1", field: "monthly_budget_usd", before: null, after: 30 }]
};

let current: OrgBudget;
let refusal: Error | null;

function serve() {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      expect(path).toBe("/org/budget/shares");
      if (refusal) throw refusal;
      const { shares } = JSON.parse(String(init.body)) as { shares: Array<{ project_id: string | null; amount_usd: number }> };
      current = { ...current, shares: current.shares.map((line) => ({ ...line, share_usd: shares.find((s) => s.project_id === line.project_id)?.amount_usd ?? null })), audit: [{ ...BASE.audit[0], id: 9 }, ...current.audit] };
      return current;
    }
    expect(path).toBe("/org/budget");
    return current;
  });
}
const puts = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "PUT").map(([, init]) => JSON.parse(String((init as RequestInit).body)));
const field = (name: string) => screen.getByLabelText(`Share for ${name}`);

beforeEach(() => { apiRequest.mockReset(); current = BASE; refusal = null; serve(); });
afterEach(cleanup);

describe("Budget (administrator)", () => {
  it("shows the budget the platform set, read only, and where the organization stands", async () => {
    render(<BudgetPanel />);
    expect(await screen.findByText("$100.00")).toBeInTheDocument();
    expect(screen.getByText(/requests are refused when it is used up/)).toBeInTheDocument();
    expect(screen.getByText(/used so far this month \(64%\)/)).toBeInTheDocument();
    expect(screen.getByText(/Tokens per minute: 20,000 · Models: haiku/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Monthly budget/)).toBeNull(); // the administrator cannot change it
  });

  it("lists every workspace, then everything else, with the current shares", async () => {
    render(<BudgetPanel />);
    expect(await screen.findByLabelText("Share for Finance")).toHaveValue("30");
    expect(field("Legal")).toHaveValue("");
    expect(field("Everything else")).toHaveValue("");
    expect(screen.getByText(/Personal chat and questions to the whole organization's documents/)).toBeInTheDocument();
    expect(screen.getByText("80%")).toBeInTheDocument(); // Finance used $24 of $30
  });

  it("adds up the shares as they are typed and says how much is left to give out", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Legal"), { target: { value: "20.5" } });
    expect(screen.getByText(/Allocated/).textContent).toBe("Allocated $50.50 of $100.00 · $49.50 left to give out");
  });

  it("refuses a split above the budget before it is sent, and says why", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Legal"), { target: { value: "80" } });
    expect(screen.getByRole("alert")).toHaveTextContent("These shares add up to $110.00, more than the monthly budget of $100.00.");
    expect(screen.getByRole("button", { name: "Save split" })).toBeDisabled();
    expect(puts()).toEqual([]);
  });

  it("allows a split of exactly the budget", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Legal"), { target: { value: "70" } });
    expect(screen.getByRole("button", { name: "Save split" })).toBeEnabled();
  });

  it("will not send an amount that is not a number", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Legal"), { target: { value: "lots" } });
    expect(screen.getByRole("alert")).toHaveTextContent("A share must be an amount in dollars");
    expect(field("Legal")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Save split" })).toBeDisabled();
  });

  it("saves only the workspaces with a share, everything else as a null workspace", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Everything else"), { target: { value: "10" } });
    fireEvent.change(field("Finance"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save split" }));

    expect(await screen.findByText(/The split was saved\. It applies to new requests at once\./)).toBeInTheDocument();
    expect(puts()).toEqual([{ shares: [{ project_id: null, amount_usd: 10 }] }]);
  });

  it("keeps Save off until something has changed", async () => {
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    expect(screen.getByRole("button", { name: "Save split" })).toBeDisabled();
    fireEvent.change(field("Legal"), { target: { value: "1" } });
    expect(screen.getByRole("button", { name: "Save split" })).toBeEnabled();
  });

  it("shows the server's own words when it refuses", async () => {
    refusal = new ApiError("The shares add up to $100.00, more than the organization's monthly budget of $90.00.", 422);
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    fireEvent.change(field("Legal"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Save split" }));
    expect(await screen.findByText(/more than the organization's monthly budget of \$90\.00/)).toBeInTheDocument();
  });

  it("says there is nothing to split without a budget, and disables the shares", async () => {
    current = { ...BASE, limits: { monthly_budget_usd: null, budget_mode: "hard", tokens_per_minute: null, allowed_models: null }, status: { spent_usd: 4, percent: null, state: "none" }, shares: BASE.shares.map((line) => ({ ...line, share_usd: null })), allocated_usd: 0, unallocated_usd: null };
    render(<BudgetPanel />);
    expect(await screen.findByText(/No monthly budget is set\./)).toBeInTheDocument();
    expect(field("Finance")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save split" })).toBeDisabled();
  });

  it("tells the administrator when the platform lowered the budget below their split", async () => {
    current = { ...BASE, over_allocated: true, allocated_usd: 120, unallocated_usd: -20 };
    render(<BudgetPanel />);
    expect(await screen.findByText(/lowered your budget below the \$120\.00 you had split/)).toBeInTheDocument();
  });

  it("marks a workspace whose share is zero as blocked", async () => {
    current = { ...BASE, shares: BASE.shares.map((line) => (line.project_id === "p2" ? { ...line, share_usd: 0 } : line)) };
    render(<BudgetPanel />);
    await screen.findByLabelText("Share for Finance");
    expect(screen.getByText("Blocked")).toBeInTheDocument();
  });

  it("shows the changes, newest first, with who made them", async () => {
    render(<BudgetPanel />);
    const changes = await screen.findByRole("list", { name: "Changes to the limits" });
    expect(within(changes).getByText("Finance share: none to $30.00")).toBeInTheDocument();
    expect(within(changes).getByText(/Administrator user_admin/)).toBeInTheDocument();
  });

  it("reports a failure to load", async () => {
    apiRequest.mockImplementation(async () => { throw new Error("Limits are temporarily unavailable. Try again shortly."); });
    render(<BudgetPanel />);
    await waitFor(() => expect(screen.getByText("Limits are temporarily unavailable. Try again shortly.")).toBeInTheDocument());
  });
});
