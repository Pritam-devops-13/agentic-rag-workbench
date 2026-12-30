import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MoneyTotals, MonthProjection, OrganizationUsage } from "@/lib/platform-usage";

import { OrganizationsUsageTable } from "./organizations-usage-table";

const money = (total: number, cost: number, over: Partial<MoneyTotals> = {}): MoneyTotals => ({ calls: 3, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0, cost_usd: cost, unpriced_calls: 0, ...over });
const projection = (expected: number, over: Partial<MonthProjection> = {}): MonthProjection => ({ month: "2026-11", remaining_days: 20, basis_days: 7, month_to_date_tokens: 0, tokens: { low: 0, expected: 0, high: 0 }, month_to_date_cost_usd: 0, cost_usd: { low: expected - 2, expected, high: expected + 2 }, cost_incomplete: false, ...over });
const org = (index: number, over: Partial<OrganizationUsage> = {}): OrganizationUsage => ({ tenant_id: `org_${index}`, name: `Org ${String(index).padStart(2, "0")}`, totals: money(1000 - index * 10, 5 - index * 0.1), projection: projection(10), budget: null, ...over });
const many = (count: number) => Array.from({ length: count }, (_, index) => org(index + 1));

afterEach(cleanup);
const show = (organizations: OrganizationUsage[], onOpen = vi.fn(), whole = 10000) => { render(<OrganizationsUsageTable organizations={organizations} whole={whole} onOpen={onOpen} />); return onOpen; };
const names = () => within(screen.getByRole("table")).getAllByRole("rowheader").map((cell) => cell.textContent);

describe("OrganizationsUsageTable", () => {
  it("shows each organization's tokens, share, cost, month-end and budget", () => {
    show([org(1, { totals: money(8000, 4), projection: projection(12), budget: { monthly_budget_usd: 5, mode: "hard", spent_usd: 4, percent: 80, state: "warning" } })], vi.fn(), 10000);
    const table = screen.getByRole("table", { name: "Usage and cost by organization" });
    expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(["Organization", "Tokens", "Share", "Cost", "Month-end", "Budget"]);
    const cells = within(within(table).getAllByRole("row")[1]).getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells).toEqual(["8,000", "80%", "$4.00", "$12.00$10.00 to $14.00", "Over 80%$4.00 of $5.00"]);
  });

  it("says 'so far' when there is no history to project from, 'unpriced' when some calls had no price, and 'None' without a budget", () => {
    show([org(1, { totals: money(2000, 0.5, { unpriced_calls: 2 }), projection: projection(1.5, { basis_days: 0 }) })]);
    const row = within(screen.getAllByRole("row")[1]);
    expect(row.getByText("so far")).toBeInTheDocument();
    expect(row.getByText("2 unpriced")).toBeInTheDocument();
    expect(row.getByText("None")).toBeInTheDocument();
  });

  it("writes a real but tiny cost as such, not as $0.0000", () => {
    show([org(1, { totals: money(19, 0.00002), projection: projection(0.00002, { basis_days: 0, cost_usd: { low: 0.00002, expected: 0.00002, high: 0.00002 } }) })]);
    expect(screen.queryByText("$0.0000")).toBeNull();
    expect(screen.getAllByText("<$0.0001").length).toBeGreaterThan(0);
  });

  it("opens an organization by its name, never its id", () => {
    const onOpen = show([org(1, { tenant_id: "org_secret", name: "Acme Ltd" })]);
    fireEvent.click(screen.getByRole("button", { name: "Open Acme Ltd" }));
    expect(onOpen).toHaveBeenCalledWith("org_secret", "Acme Ltd");
    expect(screen.queryByText("org_secret")).toBeNull();
  });

  it("names an organization WorkOS gave no name by its id", () => {
    show([org(1, { tenant_id: "org_beta", name: null })]);
    expect(screen.getByRole("button", { name: "Open org_beta" })).toBeInTheDocument();
  });

  it("starts with the top five and shows the rest on request, then folds back", () => {
    show(many(8));
    expect(names()).toHaveLength(5);
    expect(screen.getByText("Showing 5 of 8 organizations")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show all 8" }));
    expect(names()).toHaveLength(8);
    expect(screen.getByText("Showing 8 organizations")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show the top 5" }));
    expect(names()).toHaveLength(5);
  });

  it("offers a search only when there are more than a handful, and finds an organization by name", () => {
    show(many(5));
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
    cleanup();
    show(many(9));
    const search = screen.getByRole("searchbox", { name: "Search organizations" });
    fireEvent.change(search, { target: { value: "org 07" } });
    expect(names()).toEqual(["Org 07"]);
    expect(screen.getByText("Showing 1 of 9 organizations")).toBeInTheDocument();
    fireEvent.change(search, { target: { value: "nothing" } });
    expect(screen.getByText("No organization matches “nothing”.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("draws each share as a bar as wide as the percentage it says", () => {
    show([org(1, { totals: money(2500, 1) })], vi.fn(), 10000);
    expect(document.querySelector(".ushare__bar > span")).toHaveStyle({ width: "25%" });
    expect(document.querySelector(".ushare__bar")).toHaveAttribute("aria-hidden", "true");
  });

  it("marks the share and the month-end as the columns a narrow card drops", () => {
    show(many(1));
    expect(document.querySelectorAll("col")).toHaveLength(6);
    expect(document.querySelectorAll("col.u-wide")).toHaveLength(1);
    expect(document.querySelectorAll("col.u-wider")).toHaveLength(1);
  });
});
