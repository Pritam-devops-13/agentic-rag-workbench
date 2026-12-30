import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import type { OrgUsage, UsageTotals } from "@/lib/org-usage";

import AnalyticsPage from "./analytics-page";

const downloadCsv = vi.fn();
vi.mock("@/features/analytics/usage-export", () => ({ downloadCsv: (...args: unknown[]) => downloadCsv(...args) }));

/** The total on the Totals cards: the same figure is in the model donut and the tables, which is the point of them. */
const totalTokens = async () => within(await screen.findByRole("region", { name: "Totals" })).findByText("3,000");

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const tally = (total: number, calls = 1, over: Partial<UsageTotals> = {}): UsageTotals => ({ calls, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0, ...over });

const USAGE: OrgUsage = {
  period: "month",
  first: "2026-11-01",
  last: "2026-11-03",
  totals: tally(3000, 6),
  by_day: [{ day: "2026-11-01", ...tally(0, 0) }, { day: "2026-11-02", ...tally(1000, 2) }, { day: "2026-11-03", ...tally(2000, 4) }],
  by_model: [{ model: "luna", ...tally(2400, 4) }, { model: "haiku", ...tally(600, 2) }],
  by_workspace: [{ project_id: "p1", ...tally(2000, 3) }, { project_id: null, ...tally(1000, 3) }],
  by_user: [{ user_id: "u_ada", ...tally(2200, 4) }, { user_id: "u_gone", ...tally(800, 2) }],
  by_workspace_user: [
    { project_id: "p1", user_id: "u_ada", ...tally(1500, 2) },
    { project_id: "p1", user_id: "u_gone", ...tally(500, 1) },
    { project_id: null, user_id: "u_ada", ...tally(700, 2) },
    { project_id: null, user_id: "u_gone", ...tally(300, 1) }
  ]
};

let answer: OrgUsage | Error;
let people: unknown[] | Error;
let spaces: unknown[] | Error;

function serve() {
  apiRequest.mockImplementation(async (path: string) => {
    if (path.startsWith("/org/usage")) {
      if (answer instanceof Error) throw answer;
      return { ...answer, period: new URL(path, "http://x").searchParams.get("period") };
    }
    if (path === "/org/members") { if (people instanceof Error) throw people; return people; }
    if (path === "/projects") { if (spaces instanceof Error) throw spaces; return spaces; }
    throw new Error(`unexpected ${path}`);
  });
}

function open(features: Record<string, boolean> = { usage_admin: true }) {
  return render(<WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: "admin", features }}><AnalyticsPage /></WorkspaceUserProvider>);
}
const usageCalls = () => apiRequest.mock.calls.map(([path]) => String(path)).filter((path) => path.startsWith("/org/usage"));

beforeEach(() => {
  apiRequest.mockReset();
  downloadCsv.mockReset();
  answer = USAGE;
  people = [{ user_id: "u_ada", name: "Ada Lovelace", email: "ada@example.com", role: "admin" }];
  spaces = [{ id: "p1", name: "Finance", description: "", collection_count: 0 }];
  serve();
});
afterEach(cleanup);

describe("Analytics", () => {
  it("asks nothing and says so for anyone who is not allowed", () => {
    open({ access_admin: false, usage_admin: false });
    expect(screen.getByRole("alert")).toHaveTextContent("Only administrators can see analytics");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("offers the Budget tab only to an administrator who may split the budget, and shows it when chosen", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === "/org/budget") return { limits: { monthly_budget_usd: null, budget_mode: "hard", tokens_per_minute: null, allowed_models: null }, status: { spent_usd: 0, percent: null, state: "none" }, shares: [], allocated_usd: 0, effective_models: null, unallocated_usd: null, over_allocated: false, audit: [] };
      if (path.startsWith("/org/usage")) return USAGE;
      return path === "/org/members" ? people : spaces;
    });
    open({ usage_admin: true, budget_admin: true });
    fireEvent.click(await screen.findByRole("tab", { name: "Budget" }));
    expect(await screen.findByText(/No monthly budget is set\./)).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Period" })).toBeNull(); // the period belongs to the usage view
    fireEvent.click(screen.getByRole("tab", { name: "Usage" }));
    expect(await totalTokens()).toBeInTheDocument();
  });

  it("has no tabs for an administrator without the budget permission", async () => {
    open({ usage_admin: true });
    await totalTokens();
    expect(screen.queryByRole("tablist", { name: "Analytics views" })).toBeNull(); // the breakdown's own tabs are another list
  });

  it("shows the totals for this month first", async () => {
    open();
    expect(await totalTokens()).toBeInTheDocument();
    expect(usageCalls()).toEqual(["/org/usage?period=month"]);
    expect(screen.getByText("Total tokens")).toBeInTheDocument();
    expect(screen.getByText("Model calls")).toBeInTheDocument();
    expect(screen.queryByText(/\$/)).not.toBeInTheDocument(); // counts only: no money
  });

  it("shows each model's share of the tokens as a ring and a list, in tokens and never in money", async () => {
    open();
    await totalTokens();
    expect(screen.getByRole("heading", { name: "Tokens by model" })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Tokens by model, as a list" })).toBeInTheDocument();
    expect(screen.getByText("Shares of tokens, not of cost.")).toBeInTheDocument();
    expect(screen.queryByText(/\$/)).not.toBeInTheDocument();
  });

  it("lists the tokens of each model, largest first", async () => {
    open();
    const table = await screen.findByRole("table", { name: "Tokens by model" });
    const rows = within(table).getAllByRole("row").slice(1);
    // sent | written | total | calls | share (the bar is decoration, hidden from assistive technology)
    const figures = rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent).join("|"));
    expect(figures).toEqual(["1,920|480|2,400|4|80%", "480|120|600|2|20%"]);
    expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent("luna");
    expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent("haiku");
  });

  it("puts the three breakdowns in one card with a tab for each, models first", async () => {
    open();
    await totalTokens();
    expect(screen.getByRole("heading", { name: "Usage breakdown" })).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((node) => node.textContent)).toEqual(["By model", "By workspace", "By person"]);
    expect(screen.getByRole("tab", { name: "By model" })).toHaveAttribute("aria-selected", "true");
  });

  it("says what each figure on the strip means: its share of all tokens, and the size of a call", async () => {
    open();
    const totals = within(await screen.findByRole("region", { name: "Totals" }));
    expect(totals.getByText("Sent plus written")).toBeInTheDocument();
    expect(totals.getByText("80% of all tokens · input")).toBeInTheDocument();
    expect(totals.getByText("20% of all tokens · output")).toBeInTheDocument();
    expect(totals.getByText("500 tokens per call")).toBeInTheDocument(); // one line, so the numbers on the strip line up
    expect(screen.getByText("1 Nov to 3 Nov · 6 model calls · last use 3 Nov")).toBeInTheDocument();
  });

  it("explains a model call once, in the note at the foot, not under a figure", async () => {
    open();
    await totalTokens();
    expect(screen.getByText(/A model call is one request to a model; an agent run makes several\./)).toBeInTheDocument();
  });

  it("writes a figure of ten million or more short so that it fits its card, with the whole number on hover", async () => {
    answer = { ...USAGE, totals: tally(12_345_678, 6) };
    open();
    const totals = within(await screen.findByRole("region", { name: "Totals" }));
    const big = await totals.findByText("12.3M");
    expect(big).toHaveAttribute("title", "12,345,678");
    expect(totals.getByText("2,469,136")).not.toHaveAttribute("title"); // a smaller one is written out
  });

  it("notes what stands out only when something does, and says nothing of one model, one person and one day", async () => {
    open();
    const note = within(await screen.findByRole("complementary", { name: "Worth noting" }));
    expect(note.getByText("luna accounts for 80% of all tokens.")).toBeInTheDocument();
    cleanup();
    answer = { ...USAGE, by_model: [{ model: "luna", ...tally(3000, 6) }], by_user: [{ user_id: "u_ada", ...tally(3000, 6) }] };
    open();
    await totalTokens();
    expect(screen.queryByRole("complementary", { name: "Worth noting" })).toBeNull();
  });

  it("draws the share ring only when there are models to compare", async () => {
    answer = { ...USAGE, by_model: [{ model: "luna", ...tally(3000, 6) }] };
    open();
    await totalTokens();
    expect(screen.queryByRole("heading", { name: "Tokens by model" })).toBeNull();
    expect(screen.getByRole("table", { name: "Tokens by model" })).toBeInTheDocument(); // the table still says it
  });

  it("keeps the figures at full strength while new ones load, and says they are being replaced", async () => {
    open();
    await totalTokens();
    let release: (value: unknown) => void = () => {};
    apiRequest.mockImplementation((path: string) => path === "/org/usage?period=7d" ? new Promise((resolve) => { release = resolve; }) : Promise.resolve([]));
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    expect(await screen.findByText("Updating…")).toBeInTheDocument();
    expect(document.querySelector(".analytics-report")).not.toHaveClass("is-stale"); // never faded
    expect(screen.getByRole("region", { name: "Totals" })).toBeInTheDocument(); // the old figures stay
    release({ ...USAGE, period: "7d" });
    await waitFor(() => expect(screen.queryByText("Updating…")).toBeNull());
  });

  it("exports the figures on screen as a CSV, with the names the screen shows", async () => {
    answer = { ...USAGE, by_model: [{ model: "luna", model_id: "gpt-6-luna", ...tally(2400, 4) }, { model: "haiku", ...tally(600, 2) }] };
    open();
    await screen.findByText("Ada Lovelace", { exact: false }).catch(() => null);
    await totalTokens();
    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    expect(downloadCsv).toHaveBeenCalledTimes(1);
    const [filename, text] = downloadCsv.mock.calls[0] as [string, string];
    expect(filename).toBe("token-usage_2026-11-01_to_2026-11-03.csv");
    expect(text).toContain("model,gpt-6-luna,,1920,480,2400,4");
    expect(text).toContain("model,haiku,,480,120,600,2");
    expect(text).toContain("workspace,No workspace,,");
    expect(await screen.findByText("Downloaded token-usage_2026-11-01_to_2026-11-03.csv")).toBeInTheDocument();
  });

  it("has nothing to export when nothing was used", async () => {
    answer = { ...USAGE, totals: tally(0, 0), by_model: [], by_workspace: [], by_user: [], by_workspace_user: [], by_day: [] };
    open();
    await screen.findByText("No usage in this period");
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeDisabled();
  });

  it("names each model by what its provider calls it, and by its own name when the server has no id for it", async () => {
    answer = { ...USAGE, by_model: [{ model: "luna", model_id: "gpt-6-luna", ...tally(2400, 4) }, { model: "haiku", model_id: null, ...tally(600, 2) }] };
    open();
    const table = await screen.findByRole("table", { name: "Tokens by model" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent("gpt-6-luna");
    expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent("haiku");
    const legend = screen.getByRole("list", { name: "Tokens by model, as a list" });
    expect(within(legend).getByText("gpt-6-luna")).toBeInTheDocument();
    expect(within(legend).queryByText("luna")).toBeNull();
  });

  it("names each workspace and says what 'no workspace' means", async () => {
    open();
    fireEvent.click(await screen.findByRole("tab", { name: "By workspace" }));
    const table = await screen.findByRole("table", { name: /Tokens by workspace/ });
    await within(table).findByText("Finance");
    expect(within(table).getByText("No workspace")).toBeInTheDocument();
    expect(within(table).getByText(/Personal chat and questions to the whole organization/)).toBeInTheDocument();
  });

  it("opens a workspace to show the people who used it", async () => {
    open();
    fireEvent.click(await screen.findByRole("tab", { name: "By workspace" }));
    const table = await screen.findByRole("table", { name: /Tokens by workspace/ });
    await within(table).findByText("Finance");
    expect(within(table).queryByText("Ada Lovelace")).not.toBeInTheDocument();

    fireEvent.click(within(table).getByRole("button", { name: "Show people in Finance" }));

    expect(within(table).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(table).getAllByText(/Former member/).length).toBe(1); // the person who left, only in the opened workspace
    expect(within(table).getByRole("button", { name: "Hide people in Finance" })).toHaveAttribute("aria-expanded", "true");
  });

  it("names people, falls back to a former member for an id the directory no longer has", async () => {
    open();
    fireEvent.click(await screen.findByRole("tab", { name: "By person" }));
    const table = await screen.findByRole("table", { name: "Tokens by person" });
    expect(await within(table).findByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(table).getByText("ada@example.com")).toBeInTheDocument();
    expect(within(table).getByText(/Former member \(u_gone\)/)).toBeInTheDocument();
  });

  it("changes the period and asks again", async () => {
    open();
    await totalTokens();
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(usageCalls()).toEqual(["/org/usage?period=month", "/org/usage?period=7d"]));
    expect(screen.getByRole("button", { name: "7 days" })).toHaveAttribute("aria-pressed", "true");
  });

  it("says plainly when nothing was used", async () => {
    answer = { ...USAGE, totals: tally(0, 0), by_model: [], by_workspace: [], by_user: [], by_workspace_user: [], by_day: [] };
    open();
    expect(await screen.findByText("No usage in this period")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("reports a failure and keeps the page usable", async () => {
    answer = new Error("Usage figures are temporarily unavailable. Try again shortly.");
    open();
    expect(await screen.findByText("Usage figures are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
    answer = USAGE;
    fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
    expect(await totalTokens()).toBeInTheDocument();
  });

  it("still shows the numbers, with short ids and a note, when the names cannot be loaded", async () => {
    people = new Error("directory down");
    spaces = new Error("workspaces down");
    open();
    expect(await screen.findByText(/Some names could not be loaded/)).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Totals" })).getByText("3,000")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "By workspace" }));
    expect(screen.getAllByText(/Deleted workspace/).length).toBeGreaterThan(0);
  });

  it("says how many tokens are estimates", async () => {
    answer = { ...USAGE, totals: { ...USAGE.totals, estimated_tokens: 250 } };
    open();
    expect(await screen.findByText(/250 tokens are estimates/)).toBeInTheDocument();
  });
});
