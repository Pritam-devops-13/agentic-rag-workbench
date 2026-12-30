import { describe, expect, it } from "vitest";

import { formatRange, formatUsd, organizationLabel, personName, platformCsvFilename, platformUsageCsv, projectionCaveat, workspaceName, type MonthProjection, type PlatformUsage } from "./platform-usage";

const range = (low: number, expected: number, high: number) => ({ low, expected, high });
const projection = (basis_days: number): MonthProjection => ({ month: "2026-11", remaining_days: 5, basis_days, month_to_date_tokens: 0, tokens: range(0, 0, 0), month_to_date_cost_usd: 0, cost_usd: range(0, 0, 0), cost_incomplete: false });

describe("platform usage helpers", () => {
  it("writes dollars with cents from a dollar up and four decimals below it", () => {
    expect(formatUsd(1234.5)).toBe("$1,234.50");
    expect(formatUsd(0.0345)).toBe("$0.0345");
    expect(formatUsd(0)).toBe("$0.00");
  });

  it("writes a range, or one figure when it has no width", () => {
    expect(formatRange(range(11, 13, 15))).toBe("$11.00 to $15.00");
    expect(formatRange(range(13, 13, 13))).toBe("$13.00");
  });

  it("names an organization by name, else by id", () => {
    expect(organizationLabel({ tenant_id: "org_1", name: "Acme" })).toBe("Acme");
    expect(organizationLabel({ tenant_id: "org_1", name: null })).toBe("org_1");
  });

  it("names people and workspaces, with fallbacks that never show a whole id", () => {
    expect(personName("u1", "Ada")).toBe("Ada");
    expect(personName("user_01HXYZABCDEFGHIJ", null)).toBe("Former member (EFGHIJ)");
    expect(workspaceName("p1", "Finance")).toBe("Finance");
    expect(workspaceName(null, null)).toBe("No workspace");
    expect(workspaceName("proj_0123456789", null)).toBe("Deleted workspace (456789)");
  });

  it("warns only when there is no history to project from", () => {
    expect(projectionCaveat(projection(0))).toMatch(/Not enough history/);
    expect(projectionCaveat(projection(7))).toBeNull();
  });

  it("never writes a real but tiny cost as nothing: under the smallest amount it is '<$0.0001'", () => {
    expect(formatUsd(0.00001)).toBe("<$0.0001");
    expect(formatUsd(0.000049)).toBe("<$0.0001");
    expect(formatUsd(0.00005)).toBe("$0.0001"); // rounds up to a figure that can be written
    expect(formatUsd(0.0001)).toBe("$0.0001");
    expect(formatUsd(0)).toBe("$0.00"); // nothing is nothing
  });

  it("says in a few words that there is not enough history, and nothing otherwise", () => {
    expect(projectionCaveat(projection(0))).toBe("Not enough history yet");
    expect(projectionCaveat(projection(3))).toBeNull();
  });
});

describe("platformUsageCsv", () => {
  const totals = (total: number, cost: number, unpriced = 0) => ({ calls: 2, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0, cost_usd: cost, unpriced_calls: unpriced });
  const usage = {
    period: "month", first: "2026-11-01", last: "2026-11-05", totals: totals(1000, 5), projection: projection(7), names_complete: true,
    organizations: [
      { tenant_id: "org_acme", name: "Acme, Ltd", totals: totals(800, 4), projection: { ...projection(7), cost_usd: range(10, 12, 14) }, budget: { monthly_budget_usd: 20, mode: "hard", spent_usd: 4, percent: 20, state: "ok" } },
      { tenant_id: "org_beta", name: null, totals: totals(200, 1, 1), projection: { ...projection(0), cost_usd: range(1, 1, 1) }, budget: null },
      { tenant_id: "org_evil", name: "=HYPERLINK(\"http://evil\")", totals: totals(0, 0), projection: projection(0), budget: null }
    ]
  } as unknown as PlatformUsage;

  it("is a row for each organization with what it used, spent, will spend and how it stands against its budget", () => {
    const lines = platformUsageCsv(usage).split("\r\n").filter(Boolean);
    expect(lines[0]).toBe("\uFEFForganization,sent_tokens,written_tokens,total_tokens,calls,cost_usd,unpriced_calls,month_end_expected_usd,budget_state,budget_spent_usd,budget_limit_usd");
    expect(lines[1]).toBe('"Acme, Ltd",640,160,800,2,4,0,12,ok,4,20'); // a comma in a name is quoted
    expect(lines[2]).toBe("org_beta,160,40,200,2,1,1,1,none,,"); // a name WorkOS did not give is its id; no budget is blank, not zero
  });

  it("cannot be turned into a formula by an organization's name", () => {
    expect(platformUsageCsv(usage)).toContain("\"'=HYPERLINK(\"\"http://evil\"\")\",");
  });

  it("is named for the days it covers", () => {
    expect(platformCsvFilename(usage)).toBe("platform-usage_2026-11-01_to_2026-11-05.csv");
  });
});
