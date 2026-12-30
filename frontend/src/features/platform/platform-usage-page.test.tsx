import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import type { MoneyTotals, MonthProjection, OrganizationDetail, PlatformUsage } from "@/lib/platform-usage";

import PlatformUsagePage from "./platform-usage-page";

const downloadCsv = vi.fn();
vi.mock("@/features/analytics/usage-export", () => ({ downloadCsv: (...args: unknown[]) => downloadCsv(...args) }));

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const money = (total: number, cost: number, over: Partial<MoneyTotals> = {}): MoneyTotals => ({ calls: 3, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0, cost_usd: cost, unpriced_calls: 0, ...over });
const projection = (expected: number, over: Partial<MonthProjection> = {}): MonthProjection => ({
  month: "2026-11", remaining_days: 20, basis_days: 7, month_to_date_tokens: 8000, tokens: { low: 9000, expected: 24000, high: 30000 },
  month_to_date_cost_usd: 4, cost_usd: { low: expected - 2, expected, high: expected + 2 }, cost_incomplete: false, ...over
});

const LIST: PlatformUsage = {
  period: "month", first: "2026-11-01", last: "2026-11-10", totals: money(10000, 4.5, { unpriced_calls: 2 }), projection: projection(13),
  names_complete: true,
  organizations: [
    { tenant_id: "org_acme", name: "Acme Ltd", totals: money(8000, 4), projection: projection(12), budget: { monthly_budget_usd: 5, mode: "hard", spent_usd: 4, percent: 80, state: "warning" } },
    { tenant_id: "org_beta", name: null, totals: money(2000, 0.5, { unpriced_calls: 2 }), projection: projection(1.5, { basis_days: 0 }), budget: null }
  ]
};

const DETAIL: OrganizationDetail = {
  tenant_id: "org_acme", name: "Acme Ltd", period: "month", first: "2026-11-01", last: "2026-11-02", totals: money(8000, 4), projection: projection(12), names_complete: true,
  by_day: [{ day: "2026-11-01", ...money(3000, 1.5) }, { day: "2026-11-02", ...money(5000, 2.5) }],
  by_model: [{ model: "luna", ...money(7000, 3.9) }, { model: "haiku", ...money(1000, 0.1) }],
  by_workspace: [{ project_id: "p1", name: "Finance", ...money(6000, 3) }, { project_id: null, name: null, ...money(2000, 1) }],
  by_user: [{ user_id: "u_ada", name: "Ada Lovelace", ...money(7000, 3.5) }, { user_id: "u_gone", name: null, ...money(1000, 0.5) }],
  by_workspace_user: [
    { project_id: "p1", user_id: "u_ada", name: "Ada Lovelace", ...money(6000, 3) },
    { project_id: null, user_id: "u_ada", name: "Ada Lovelace", ...money(1000, 0.5) },
    { project_id: null, user_id: "u_gone", name: null, ...money(1000, 0.5) }
  ]
};

let list: PlatformUsage | Error;
let detail: OrganizationDetail | Error;

function serve() {
  apiRequest.mockImplementation(async (path: string) => {
    if (path.startsWith("/platform/usage")) { if (list instanceof Error) throw list; return list; }
    if (path.startsWith("/platform/organizations/")) { if (detail instanceof Error) throw detail; return detail; }
    throw new Error(`unexpected ${path}`);
  });
}

function open(platform: boolean = true) {
  const user = { workos_id: "u1", tenant_id: "org_platform", role: "member", platform: platform ? { role: "supervisor", permissions: ["platform:usage_read"] } : null };
  return render(<WorkspaceUserProvider user={user}><PlatformUsagePage /></WorkspaceUserProvider>);
}
const calls = () => apiRequest.mock.calls.map(([path]) => String(path));
const usageCalls = () => calls().filter((path) => path.startsWith("/platform/usage"));

beforeEach(() => { apiRequest.mockReset(); downloadCsv.mockReset(); list = LIST; detail = DETAIL; serve(); });
afterEach(() => { cleanup(); window.history.replaceState(null, "", "/app/usage"); }); // an address left behind would open an organization in the next test

describe("Platform usage", () => {
  it("keeps the figures at full strength while a new period loads, and says they are being replaced", async () => {
    open();
    await screen.findByText("10,000");
    let release: (value: unknown) => void = () => {};
    apiRequest.mockImplementation((path: string) => path.startsWith("/platform/usage") ? new Promise((resolve) => { release = resolve; }) : Promise.resolve({}));
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    expect(await screen.findByText("Updating…")).toBeInTheDocument();
    expect(document.querySelector(".analytics-report")).not.toHaveClass("is-stale"); // never faded
    expect(screen.getByText("10,000")).toBeInTheDocument(); // the old figures stay
    release(LIST);
    await waitFor(() => expect(screen.queryByText("Updating…")).toBeNull());
  });

  it("asks nothing and says so for anyone who is not the supervisor", () => {
    open(false);
    expect(screen.getByRole("alert")).toHaveTextContent("Only the platform supervisor can see this");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("shows the totals, the cost and the projected month-end with its range", async () => {
    open();
    expect(await screen.findByText("10,000")).toBeInTheDocument();
    expect(usageCalls()).toEqual(["/platform/usage?period=month"]);
    expect(screen.getByText("$4.50")).toBeInTheDocument();
    expect(screen.getByText("Incomplete: 2 calls used a model with no price")).toBeInTheDocument();
    expect(screen.getByText("Projected month-end cost")).toBeInTheDocument();
    expect(screen.getByText("$13.00")).toBeInTheDocument();
    expect(screen.getByText(/\$11\.00 to \$15\.00 · 20 days left/)).toBeInTheDocument();
    expect(screen.getByText(/It is a trend, not a forecast/)).toBeInTheDocument();
  });

  it("puts the organizations before the charts: they are the answer to what the page is for", async () => {
    list = { ...LIST, projection: projection(13, { daily_cost_usd: [0.4, 0.4, 0.4] }), by_model: [{ model: "luna", ...money(7000, 3.9) }, { model: "haiku", ...money(3000, 0.6) }] };
    serve();
    open();
    const organizations = await screen.findByRole("heading", { name: "By organization" });
    const chart = screen.getByRole("heading", { name: "Platform cost this month" });
    expect(organizations.compareDocumentPosition(chart) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("exports every organization's row as a CSV, named for the days", async () => {
    open();
    await screen.findByText("10,000");
    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    expect(downloadCsv).toHaveBeenCalledTimes(1);
    const [filename, text] = downloadCsv.mock.calls[0] as [string, string];
    expect(filename).toBe("platform-usage_2026-11-01_to_2026-11-10.csv");
    expect(text).toContain("Acme Ltd,6400,1600,8000,3,4,0,12,warning,4,5");
    expect(text).toContain("org_beta,");
    expect(await screen.findByText("Downloaded platform-usage_2026-11-01_to_2026-11-10.csv")).toBeInTheDocument();
  });

  it("offers no export when nothing was used", async () => {
    list = { ...LIST, organizations: [], totals: money(0, 0) };
    serve();
    open();
    await screen.findByText("No usage in this period");
    expect(screen.queryByRole("button", { name: "Export CSV" })).toBeNull();
    cleanup();
    detail = { ...DETAIL, totals: money(0, 0, { calls: 0 }), by_day: [], by_model: [], by_workspace: [], by_user: [], by_workspace_user: [] };
    list = LIST;
    serve();
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
    await screen.findByText("No usage in this period");
    expect(screen.queryByRole("button", { name: "Export CSV" })).toBeNull();
  });

  it("writes one day as one day, not '5 Nov to 5 Nov'", async () => {
    list = { ...LIST, first: "2026-11-05", last: "2026-11-05" };
    serve();
    open();
    await screen.findByText("10,000");
    expect(screen.getByText("5 Nov")).toBeInTheDocument();
    expect(screen.queryByText("5 Nov to 5 Nov")).toBeNull();
  });

  it("writes a real but tiny cost as '<$0.0001' and the missing history in a few words", async () => {
    list = { ...LIST, totals: money(19, 0.00002), projection: projection(0.00002, { basis_days: 0, cost_usd: { low: 0.00002, expected: 0.00002, high: 0.00002 } }), organizations: [LIST.organizations[0]] };
    serve();
    open();
    await screen.findByText("19");
    expect(screen.queryByText("$0.0000")).toBeNull();
    expect(screen.getAllByText("<$0.0001").length).toBeGreaterThan(1);
    expect(screen.getByText("Not enough history yet")).toBeInTheDocument();
  });

  it("gives the chart the whole row when there is only one model: no ring of one slice", async () => {
    list = { ...LIST, projection: projection(13, { daily_cost_usd: [0.4, 0.4, 0.4] }), by_model: [{ model: "luna", ...money(10000, 4.5) }] };
    serve();
    open();
    await screen.findByRole("heading", { name: "Platform cost this month" });
    expect(screen.queryByRole("heading", { name: "Cost by model" })).toBeNull();
    expect(document.querySelector(".usage-charts")).toHaveClass("usage-charts--single");
  });

  it("lists every organization by name, or by id when the name could not be read", async () => {
    list = { ...LIST, names_complete: false };
    serve();
    open();
    const table = await screen.findByRole("table", { name: "Usage and cost by organization" });
    expect(within(table).getByRole("button", { name: "Open Acme Ltd" })).toBeInTheDocument();
    expect(within(table).getByRole("button", { name: "Open org_beta" })).toBeInTheDocument();
    expect(screen.getByText(/Some organization names could not be loaded/)).toBeInTheDocument();
  });

  it("shows each organization's month-end, or 'so far' when it has no history to project from", async () => {
    open();
    const table = await screen.findByRole("table", { name: "Usage and cost by organization" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText("$12.00")).toBeInTheDocument();
    expect(within(rows[1]).getByText("so far")).toBeInTheDocument();
    expect(within(rows[1]).getByText("2 unpriced")).toBeInTheDocument();
  });

  it("shows each organization's budget state, or none when no budget is set", async () => {
    open();
    const table = await screen.findByRole("table", { name: "Usage and cost by organization" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText("Over 80%")).toBeInTheDocument();
    expect(within(rows[0]).getByText("$4.00 of $5.00")).toBeInTheDocument();
    expect(within(rows[1]).getByText("None")).toBeInTheDocument();
  });

  it("changes the period and asks again", async () => {
    open();
    await screen.findByText("10,000");
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(usageCalls()).toEqual(["/platform/usage?period=month", "/platform/usage?period=7d"]));
  });

  it("says plainly when no organization used anything", async () => {
    list = { ...LIST, organizations: [], totals: money(0, 0) };
    serve();
    open();
    expect(await screen.findByText("No usage in this period")).toBeInTheDocument();
  });

  it("reports a failure, and a refresh recovers", async () => {
    list = new Error("Usage figures are temporarily unavailable. Try again shortly.");
    serve();
    open();
    expect(await screen.findByText("Usage figures are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
    list = LIST;
    fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
    expect(await screen.findByText("10,000")).toBeInTheDocument();
  });

  describe("one organization", () => {
    async function openAcme() {
      open();
      fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
      await screen.findByRole("heading", { name: "Acme Ltd", level: 1 });
    }

    it("opens it with the period kept, and goes back to the list", async () => {
      await openAcme();
      expect(calls()).toContain("/platform/organizations/org_acme/usage?period=month");
      fireEvent.click(screen.getByRole("button", { name: /All organizations/ }));
      expect(await screen.findByRole("table", { name: "Usage and cost by organization" })).toBeInTheDocument();
    });

    it("shows its cost per model, largest first", async () => {
      await openAcme();
      const table = await screen.findByRole("table", { name: "Usage and cost by model" });
      const rows = within(table).getAllByRole("row").slice(1);
      expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent("luna");
      expect(within(rows[0]).getByText("$3.90")).toBeInTheDocument();
      expect(within(rows[1]).getByText("$0.1000")).toBeInTheDocument(); // under a dollar: four decimals
    });

    it("is one card with a tab for each of model, workspace and person, and the money shows on each", async () => {
      await openAcme();
      expect((await screen.findAllByRole("tab")).map((node) => node.textContent)).toEqual(["By model", "By workspace", "By person"]);
      const headers = (name: string) => within(screen.getByRole("table", { name })).getAllByRole("columnheader").map((cell) => cell.textContent);
      expect(headers("Usage and cost by model")).toEqual(["Model", "Sent", "Written", "Total", "Calls", "Cost", "Share"]);
      fireEvent.click(screen.getByRole("tab", { name: "By person" }));
      expect(headers("Usage and cost by person")).toContain("Cost");
      expect(within(screen.getByRole("table", { name: "Usage and cost by person" })).getByText("$3.50")).toBeInTheDocument();
    });

    it("draws tokens per day on a scale, with the day's figures, in place of the old bars", async () => {
      await openAcme();
      expect(await screen.findByRole("heading", { name: "Tokens per day" })).toBeInTheDocument();
      expect(document.querySelectorAll(".uchart__axis span").length).toBeGreaterThan(1);
      expect(document.querySelector(".usage-days")).toBeNull();
      expect(screen.getByText("2 active days of 2")).toBeInTheDocument();
    });

    it("exports the organization's figures with what each cost, named for it and the days", async () => {
      await openAcme();
      fireEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
      expect(downloadCsv).toHaveBeenCalledTimes(1);
      const [filename, text] = downloadCsv.mock.calls[0] as [string, string];
      expect(filename).toBe("usage_org_acme_2026-11-01_to_2026-11-02.csv");
      expect(text.split("\r\n")[0]).toBe("\uFEFFsection,name,detail,sent_tokens,written_tokens,total_tokens,calls,cost_usd,unpriced_calls");
      expect(text).toContain("model,luna,,5600,1400,7000,3,3.9,0");
      expect(text).toContain("workspace,Finance,,4800,1200,6000,3,3,0");
      expect(text).toContain("workspace_person,Ada Lovelace,Finance,4800,1200,6000,3,3,0");
      expect(text).toContain("person,Former member (u_gone),,");
    });

    it("notes what stands out, in the organization's own words, when something does", async () => {
      await openAcme();
      expect(await screen.findByRole("complementary", { name: "Worth noting" })).toHaveTextContent("luna accounts for 87.5% of all tokens.");
    });

    it("explains a model call once, at the foot, and gives the size of a call under the figure", async () => {
      await openAcme();
      expect(await screen.findByText("2,667 tokens per call")).toBeInTheDocument();
      expect(screen.getByText(/A model call is one request to a model; an agent run makes several\./)).toBeInTheDocument();
      expect(screen.queryByText("an agent run makes several")).toBeNull();
    });

    it("names workspaces and people, and opens a workspace to show who used it", async () => {
      await openAcme();
      fireEvent.click(await screen.findByRole("tab", { name: "By workspace" }));
      const table = await screen.findByRole("table", { name: /by workspace/ });
      expect(within(table).getByText("Finance")).toBeInTheDocument();
      expect(within(table).getByText("No workspace")).toBeInTheDocument();
      expect(within(table).queryByText("Ada Lovelace")).not.toBeInTheDocument();
      fireEvent.click(within(table).getByRole("button", { name: "Show people in No workspace" }));
      expect(within(table).getByText("Ada Lovelace")).toBeInTheDocument();
      expect(within(table).getByText(/Former member \(u_gone\)/)).toBeInTheDocument();
    });

    it("lists the people of the whole organization", async () => {
      await openAcme();
      fireEvent.click(await screen.findByRole("tab", { name: "By person" }));
      const table = await screen.findByRole("table", { name: "Usage and cost by person" });
      expect(within(table).getByText("Ada Lovelace")).toBeInTheDocument();
      expect(within(table).getByText(/Former member/)).toBeInTheDocument();
    });

    it("says when some names could not be read, and still shows the numbers", async () => {
      detail = { ...DETAIL, names_complete: false };
      serve();
      await openAcme();
      expect(await screen.findByText(/Some names could not be loaded/)).toBeInTheDocument();
      expect(screen.getByText("8,000")).toBeInTheDocument();
    });

    it("reports a failure to open an organization", async () => {
      detail = new Error("No usage has been recorded for that organization.");
      serve();
      open();
      fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
      expect(await screen.findByText("No usage has been recorded for that organization.")).toBeInTheDocument();
    });
  });
});

describe("Platform usage: managing an organization is elsewhere", () => {
  it("is read only: no invitation form, limits form or default models on the Usage page", async () => {
    open();
    await screen.findByRole("table", { name: "Usage and cost by organization" });
    expect(screen.queryByRole("form", { name: /Invite people/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Default models" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Limits" })).toBeNull();
  });

  it("lists organizations by name and never shows the WorkOS id", async () => {
    open();
    const table = await screen.findByRole("table", { name: "Usage and cost by organization" });
    expect(within(table).getByRole("button", { name: "Open Acme Ltd" })).toBeInTheDocument();
    expect(within(table).queryByText("org_acme")).toBeNull();
  });

  it("links an organization's page to where its people, models and limits are managed", async () => {
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
    const link = await screen.findByRole("link", { name: "Manage this organization" });
    expect(link).toHaveAttribute("href", "/app/organizations?org=org_acme");
  });

  it("shows the empty state when nothing was used", async () => {
    list = { ...LIST, organizations: [], totals: money(0, 0) };
    serve();
    open();
    expect(await screen.findByText("No usage in this period")).toBeInTheDocument();
  });
});

describe("Platform usage: an API older than this screen", () => {
  it("shows the page without the budget field instead of crashing", async () => {
    const answer = structuredClone(LIST) as unknown as { organizations: Array<Record<string, unknown>> };
    for (const org of answer.organizations) delete org.budget;
    list = answer as unknown as PlatformUsage;
    serve();
    open();
    expect(await screen.findByRole("table", { name: "Usage and cost by organization" })).toBeInTheDocument();
    expect(screen.queryByText("This page hit a problem")).toBeNull();
  });
});

describe("Platform usage: opened from another page", () => {
  it("opens the organization named in the address, by its name, with the period kept", async () => {
    window.history.replaceState(null, "", "/app/usage?org=org_acme&name=Acme%20Ltd");
    open();
    expect(await screen.findByRole("heading", { name: "Acme Ltd", level: 1 })).toBeInTheDocument();
    await waitFor(() => expect(calls().some((path) => path.startsWith("/platform/organizations/org_acme/usage"))).toBe(true));
  });
});

describe("Platform usage: the cost chart and the model shares", () => {
  const series = [0.4, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4];
  const withSeries = (expected: number) => projection(expected, { month_to_date_cost_usd: 4, daily_cost_usd: series });

  it("draws the whole platform's cost this month with its projection, and no budget line", async () => {
    list = { ...LIST, projection: withSeries(13), by_model: [{ model: "luna", ...money(7000, 3.9) }, { model: "haiku", ...money(3000, 0.6) }] };
    serve();
    open();
    expect(await screen.findByRole("heading", { name: "Platform cost this month" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /\$4\.00 spent so far this month\. Projected month-end \$13\.00, between \$11\.00 and \$15\.00\./ })).toBeInTheDocument();
    expect(screen.queryByText(/^Budget \$/)).toBeNull(); // there is no platform-wide budget to draw
  });

  it("shows which models the platform's money goes to", async () => {
    list = { ...LIST, projection: withSeries(13), by_model: [{ model: "luna", ...money(7000, 3.9) }, { model: "haiku", ...money(3000, 0.6) }] };
    serve();
    open();
    expect(await screen.findByRole("heading", { name: "Cost by model" })).toBeInTheDocument();
    const legend = screen.getByRole("list", { name: "Cost by model, as a list" });
    expect(within(legend).getByText("luna")).toBeInTheDocument();
    expect(within(legend).getByText("87%")).toBeInTheDocument();
  });

  it("names the models in the cost share by what their provider calls them", async () => {
    list = { ...LIST, projection: withSeries(13), by_model: [{ model: "luna", model_id: "gpt-6-luna", ...money(7000, 3.9) }, { model: "haiku", ...money(3000, 0.6) }] };
    serve();
    open();
    const legend = await screen.findByRole("list", { name: "Cost by model, as a list" });
    expect(within(legend).getByText("gpt-6-luna")).toBeInTheDocument();
    expect(within(legend).getByText("haiku")).toBeInTheDocument();
    expect(within(legend).queryByText("luna")).toBeNull();
  });

  it("keeps working, with no chart, against an API that sends neither the series nor the models", async () => {
    open();
    expect(await screen.findByText("10,000")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Platform cost this month" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Cost by model" })).toBeNull();
    expect(screen.getByRole("heading", { name: "By organization" })).toBeInTheDocument();
  });

  it("draws one organization's cost with the budget the supervisor set for it", async () => {
    detail = { ...DETAIL, projection: withSeries(12), budget: { monthly_budget_usd: 5, mode: "hard", spent_usd: 4, percent: 80, state: "warning" } };
    serve();
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
    expect(await screen.findByRole("heading", { name: "Cost this month" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Monthly budget \$5\.00 \(requests are refused when it is used up\)/ })).toBeInTheDocument();
    expect(screen.getByText("Budget $5.00")).toBeInTheDocument();
    const donut = await screen.findByRole("heading", { name: "Cost by model" });
    expect(donut).toBeInTheDocument();
  });

  it("draws an organization with no budget without a budget line", async () => {
    detail = { ...DETAIL, projection: withSeries(12), budget: null };
    serve();
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Open Acme Ltd" }));
    await screen.findByRole("heading", { name: "Cost this month" });
    expect(screen.queryByText(/^Budget \$/)).toBeNull();
  });
});
