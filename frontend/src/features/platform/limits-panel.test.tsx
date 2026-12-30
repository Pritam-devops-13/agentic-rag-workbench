import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { SupervisorLimits } from "@/lib/limits";

import { LimitsPanel } from "./limits-panel";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const BASE: SupervisorLimits = {
  tenant_id: "org_acme", name: "Acme Ltd",
  limits: { monthly_budget_usd: 100, budget_mode: "hard", tokens_per_minute: 20000, allowed_models: ["haiku"] },
  status: { spent_usd: 64, percent: 64, state: "ok" },
  shares: [
    { project_id: "p1", name: "Finance", share_usd: 30, spent_usd: 24, percent: 80, state: "warning" },
    { project_id: null, name: null, share_usd: null, spent_usd: 40, percent: null, state: "none" }
  ],
  allocated_usd: 30, over_allocated: false, available_models: ["haiku", "luna"], platform_default_models: ["haiku", "luna"], effective_models: ["haiku"], updated_at: "2026-11-05T09:00:00Z", updated_by: "user_s",
  audit: [
    { id: 7, at: "2026-11-05T09:00:00Z", actor_id: "user_s", actor_role: "supervisor", about: "organization", workspace_id: null, field: "monthly_budget_usd", before: null, after: 100 },
    { id: 6, at: "2026-11-05T08:00:00Z", actor_id: "user_admin", actor_role: "admin", about: "workspace", workspace_id: "p1", field: "monthly_budget_usd", before: null, after: 30 }
  ]
};

let current: SupervisorLimits;
let refusal: Error | null;

function serve() {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      if (refusal) throw refusal;
      const body = JSON.parse(String(init.body));
      current = { ...current, limits: body, updated_at: "2026-11-05T10:00:00Z" };
      return current;
    }
    expect(path).toBe("/platform/organizations/org_acme/limits");
    return current;
  });
}
const puts = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "PUT").map(([, init]) => JSON.parse(String((init as RequestInit).body)));

beforeEach(() => { apiRequest.mockReset(); current = BASE; refusal = null; serve(); });
afterEach(cleanup);

describe("Limits (supervisor)", () => {
  it("shows the current limits in the form and where the organization stands", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByLabelText("Monthly budget (USD)")).toHaveValue("100");
    expect(screen.getByLabelText("Tokens per minute")).toHaveValue("20000");
    expect(screen.getByLabelText(/Follow the platform default/)).not.toBeChecked();
    expect(screen.getByLabelText(/Select specific models/)).toBeChecked();
    expect(screen.getByLabelText("haiku")).toBeChecked();
    expect(screen.getByLabelText("luna")).not.toBeChecked();
    expect(screen.getByText(/used this month \(64%\)/)).toBeInTheDocument();
    expect(screen.getByText("Within budget")).toBeInTheDocument();
  });

  it("shows every model as a row, read only while following the platform default, so it is clear what the organization gets", async () => {
    current = { ...BASE, limits: { ...BASE.limits, allowed_models: null }, platform_default_models: ["luna"] };
    render(<LimitsPanel tenantId="org_acme" />);
    const tiles = within(await screen.findByRole("group", { name: "Models" }));
    expect(tiles.getByLabelText("luna")).toBeChecked();
    expect(tiles.getByLabelText("luna")).toBeDisabled();
    expect(tiles.getByLabelText("haiku")).not.toBeChecked();
    expect(tiles.getByText("In the platform default")).toBeInTheDocument();
    expect(tiles.getByText("Not in the platform default")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Select specific models/));
    expect(tiles.getByLabelText("luna")).toBeEnabled();
  });

  it("shows the budget and the model access as two cards under one Save", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    const form = await screen.findByRole("form", { name: "Limits for this organization" });
    expect(within(form).getByRole("heading", { name: "Monthly budget & limits" })).toBeInTheDocument();
    expect(within(form).getByRole("heading", { name: "Model access" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Save limits" })).toHaveLength(1);
  });

  it("shows who serves each model and what it costs, and says when a model has no price", async () => {
    current = { ...BASE, models: [
      { name: "haiku", provider: "anthropic", input_per_million_usd: 0.1, output_per_million_usd: 0.5 },
      { name: "luna", provider: null, input_per_million_usd: null, output_per_million_usd: null }
    ] };
    render(<LimitsPanel tenantId="org_acme" />);
    const rows = within(await screen.findByRole("group", { name: "Models" }));
    expect(rows.getByText("anthropic")).toBeInTheDocument();
    expect(rows.getByText("$0.10 in · $0.50 out per 1M tokens")).toBeInTheDocument();
    expect(rows.getByText("No price set")).toBeInTheDocument();
  });

  it("names each model by the provider's own id, with the name the app uses beside it", async () => {
    current = { ...BASE, models: [
      { name: "haiku", model_id: "claude-haiku-5-5", provider: "anthropic", input_per_million_usd: 0.1, output_per_million_usd: 0.5 },
      { name: "luna", model_id: null, provider: null, input_per_million_usd: null, output_per_million_usd: null }
    ] };
    render(<LimitsPanel tenantId="org_acme" />);
    const rows = within(await screen.findByRole("group", { name: "Models" }));
    expect(rows.getByLabelText("claude-haiku-5-5")).toBeChecked(); // the id is the label
    expect(rows.getByText("haiku")).toBeInTheDocument(); // and the app's name for it stays beside it
    expect(rows.getByLabelText("luna")).not.toBeChecked(); // a model made by hand has no id: its name is all there is
    fireEvent.click(rows.getByLabelText("claude-haiku-5-5"));
    fireEvent.click(rows.getByLabelText("luna"));
    fireEvent.click(screen.getByRole("button", { name: "Save limits" }));
    await waitFor(() => expect(puts()[0].allowed_models).toEqual(["luna"])); // what is saved is the name, never the id
  });

  it("does not paint the allowed models green: the checkbox says it", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    const rows = await screen.findByRole("group", { name: "Models" });
    expect(rows.querySelector(".model-row.is-on")).toBeNull();
  });

  it("works against an API that sends no model details", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    const rows = within(await screen.findByRole("group", { name: "Models" }));
    expect(rows.getByLabelText("haiku")).toBeChecked();
    expect(rows.queryByText(/per 1M tokens/)).toBeNull();
  });

  it("offers a search only when there are many models", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    await screen.findByRole("group", { name: "Models" });
    expect(screen.queryByLabelText("Search models")).toBeNull();
    cleanup();
    const many = Array.from({ length: 8 }, (_, n) => `model-${n}`);
    current = { ...BASE, available_models: many, limits: { ...BASE.limits, allowed_models: ["model-1"] } };
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.change(await screen.findByLabelText("Search models"), { target: { value: "model-3" } });
    const rows = within(screen.getByRole("group", { name: "Models" }));
    expect(rows.getAllByRole("checkbox").filter((box) => box.getAttribute("aria-label") !== "Select all models")).toHaveLength(1);
    expect(rows.getByLabelText("model-3")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search models"), { target: { value: "zzz" } });
    expect(screen.getByText(/No model matches “zzz”/)).toBeInTheDocument();
  });

  it("turns the budget off with a checkbox, not by emptying the box, and asks for a number otherwise", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    const box = await screen.findByLabelText("Monthly budget (USD)");
    fireEvent.click(screen.getByLabelText("No budget (unlimited)"));
    expect(box).toBeDisabled();
    expect(box).toHaveAttribute("placeholder", "Unlimited"); // says what it is, not a pale "1,000"
    expect(screen.getByLabelText(/Soft limit/)).toBeDisabled(); // nothing to refuse without a budget
    fireEvent.click(screen.getByLabelText("No budget (unlimited)"));
    expect(box).toBeEnabled();
    fireEvent.change(box, { target: { value: "" } });
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a monthly budget, or tick No budget (unlimited).");
    expect(screen.getByRole("button", { name: "Save limits" })).toBeDisabled();
  });

  it("explains hard and soft limits on the cards that choose them", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByText("Stop new requests when the budget is reached.")).toBeInTheDocument();
    expect(screen.getByText("Only flag usage here; nothing is refused.")).toBeInTheDocument();
  });

  it("saves the whole set of limits and says they apply at once", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.change(await screen.findByLabelText("Monthly budget (USD)"), { target: { value: "250.5" } });
    fireEvent.click(screen.getByLabelText(/Soft limit/));
    fireEvent.change(screen.getByLabelText("Tokens per minute"), { target: { value: "30,000" } });
    fireEvent.click(screen.getByLabelText("luna"));
    fireEvent.click(screen.getByRole("button", { name: "Save limits" }));

    expect(await screen.findByText(/Limits saved\. They apply to new requests at once\./)).toBeInTheDocument();
    expect(puts()).toEqual([{ monthly_budget_usd: 250.5, budget_mode: "soft", tokens_per_minute: 30000, allowed_models: ["haiku", "luna"] }]);
  });

  it("sends null for a field left blank, and null models to follow the platform default", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.click(await screen.findByLabelText("No budget (unlimited)"));
    fireEvent.click(screen.getByLabelText("No limit"));
    fireEvent.click(screen.getByLabelText(/Follow the platform default/));
    fireEvent.click(screen.getByRole("button", { name: "Save limits" }));

    await waitFor(() => expect(puts()).toEqual([{ monthly_budget_usd: null, budget_mode: "hard", tokens_per_minute: null, allowed_models: null }]));
  });

  it("will not send a budget that is not a number, or no model at all", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.change(await screen.findByLabelText("Monthly budget (USD)"), { target: { value: "lots" } });
    expect(screen.getByRole("alert")).toHaveTextContent("The monthly budget must be a number of dollars");
    expect(screen.getByRole("button", { name: "Save limits" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Monthly budget (USD)"), { target: { value: "10" } });
    fireEvent.click(screen.getByLabelText("haiku"));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose at least one model, or follow the platform default.");
    expect(puts()).toEqual([]);
  });

  it("shows the server's own words when it refuses", async () => {
    refusal = new ApiError("Not a model the platform offers: gpt-9.", 422);
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.click(await screen.findByRole("button", { name: "Save limits" }));
    expect(await screen.findByText("Not a model the platform offers: gpt-9.")).toBeInTheDocument();
  });

  it("flags a soft budget that is over, without implying anything is refused", async () => {
    current = { ...BASE, limits: { ...BASE.limits, budget_mode: "soft" }, status: { spent_usd: 130, percent: 130, state: "over" } };
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByText("Over budget")).toBeInTheDocument();
    expect(screen.getByText(/A soft budget does not refuse anything/)).toBeInTheDocument();
  });

  it("tells the supervisor when the administrator's split is now larger than the budget", async () => {
    current = { ...BASE, over_allocated: true, allocated_usd: 120 };
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByText(/split \$120\.00 among workspaces, more than this budget/)).toBeInTheDocument();
  });

  it("shows the administrator's shares read only, and the changes with who made them", async () => {
    render(<LimitsPanel tenantId="org_acme" />);
    const shares = await screen.findByRole("table", { name: /Workspace shares/ });
    expect(within(shares).getByText("Finance")).toBeInTheDocument();
    expect(within(shares).getByText("$30.00")).toBeInTheDocument();
    expect(within(shares).queryByRole("textbox")).toBeNull();
    const changes = screen.getByRole("list", { name: "Changes to the limits" });
    expect(within(changes).getByText("monthly budget: none to $100.00")).toBeInTheDocument();
    expect(within(changes).getByText("Finance share: none to $30.00")).toBeInTheDocument();
    expect(within(changes).getByText(/Platform supervisor user_s/)).toBeInTheDocument();
    expect(within(changes).getByText(/Administrator user_admin/)).toBeInTheDocument();
  });

  it("names who made a change in the changes table, with their role, and the end of the id for a former member", async () => {
    current = { ...BASE, audit: [
      { ...BASE.audit[0], actor_name: "Pritam Prachurya" },
      { ...BASE.audit[1], actor_id: "user_01M3QA88ZZD14605RTZK7YSYXB", actor_name: null }
    ] };
    const { ChangesTable } = await import("./limits-panel");
    render(<ChangesTable lines={current.audit} workspaces={new Map()} />);
    expect(screen.getByText("Pritam Prachurya")).toBeInTheDocument();
    expect(screen.getByText("Platform supervisor")).toBeInTheDocument();
    expect(screen.getByText("former member 7YSYXB")).toBeInTheDocument();
    expect(screen.queryByText(/user_01M3QA88/)).toBeNull();
  });

  it("says so when no budget is set", async () => {
    current = { ...BASE, limits: { monthly_budget_usd: null, budget_mode: "hard", tokens_per_minute: null, allowed_models: null }, status: { spent_usd: 4, percent: null, state: "none" }, shares: [], audit: [] };
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByText(/No monthly budget is set/)).toBeInTheDocument();
    expect(screen.getByText("Nothing has been changed yet.")).toBeInTheDocument();
  });

  it("reports a failure to load", async () => {
    apiRequest.mockImplementation(async () => { throw new Error("Limits are temporarily unavailable. Try again shortly."); });
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByText("Limits are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
  });
});

describe("Limits (supervisor): following the platform default", () => {
  it("starts on 'follow the default' for an organization with no list of its own, and saves null models", async () => {
    current = { ...BASE, limits: { ...BASE.limits, allowed_models: null }, effective_models: ["haiku", "luna"] };
    render(<LimitsPanel tenantId="org_acme" />);
    expect(await screen.findByLabelText(/Follow the platform default/)).toBeChecked();
    expect(screen.getByLabelText("haiku")).toBeDisabled(); // shown, so the supervisor sees what it gets, but not editable

    fireEvent.click(screen.getByRole("button", { name: "Save limits" }));

    await waitFor(() => expect(puts()[0].allowed_models).toBeNull());
  });

  it("does not list the default's models on the card: the rows below say what they are", async () => {
    current = { ...BASE, limits: { ...BASE.limits, allowed_models: null }, platform_default_models: ["haiku"] };
    render(<LimitsPanel tenantId="org_acme" />);
    const card = await screen.findByLabelText(/Follow the platform default/);
    expect(card.closest("label")).toHaveTextContent("Use the models available to all organizations.");
    expect(card.closest("label")).not.toHaveTextContent("haiku");
    expect(within(screen.getByRole("group", { name: "Models" })).getByText("In the platform default")).toBeInTheDocument();
  });

  it("starts the own list from the default's models, so a first list begins where the organization already is", async () => {
    current = { ...BASE, limits: { ...BASE.limits, allowed_models: null }, platform_default_models: ["haiku"] };
    render(<LimitsPanel tenantId="org_acme" />);
    fireEvent.click(await screen.findByLabelText(/Select specific models/));
    expect(screen.getByLabelText("haiku")).toBeChecked();
    expect(screen.getByLabelText("luna")).not.toBeChecked();
  });
});
