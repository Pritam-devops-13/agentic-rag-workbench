import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { MonthProjection } from "@/lib/platform-usage";

import { CostTrendChart } from "./cost-trend-chart";

afterEach(cleanup);

const projection = (over: Partial<MonthProjection> = {}): MonthProjection => ({
  month: "2026-11",
  remaining_days: 20,
  basis_days: 7,
  month_to_date_tokens: 0,
  tokens: { low: 0, expected: 0, high: 0 },
  month_to_date_cost_usd: 10,
  cost_usd: { low: 20, expected: 30, high: 40 },
  cost_incomplete: false,
  daily_cost_usd: Array.from({ length: 10 }, () => 1),
  ...over
});

describe("CostTrendChart", () => {
  it("describes the whole chart in one sentence for a screen reader", () => {
    render(<CostTrendChart projection={projection()} budget={{ monthly_budget_usd: 50, mode: "hard" }} />);
    const image = screen.getByRole("img");
    expect(image).toHaveAccessibleName(expect.stringContaining("$10.00 spent so far this month."));
    expect(image).toHaveAccessibleName(expect.stringContaining("Projected month-end $30.00, between $20.00 and $40.00."));
    expect(image).toHaveAccessibleName(expect.stringContaining("Monthly budget $50.00"));
  });

  it("labels what is drawn: spent, projected, the range and the budget", () => {
    render(<CostTrendChart projection={projection()} budget={{ monthly_budget_usd: 50, mode: "soft" }} />);
    const legend = screen.getByRole("list", { name: "Legend" });
    for (const text of ["Spent so far", "Projected", "Likely range", "Budget (soft)"]) expect(within(legend).getByText(text)).toBeInTheDocument();
    expect(screen.getByText("Budget $50.00")).toBeInTheDocument();
  });

  it("states how the projection is made, and that days are UTC", () => {
    render(<CostTrendChart projection={projection()} budget={null} />);
    expect(screen.getByText(/average of the last 7 full days/)).toBeInTheDocument();
    expect(screen.getByText(/Days are UTC/)).toBeInTheDocument();
  });

  it("leaves the range and the budget out of the legend when they are not drawn", () => {
    render(<CostTrendChart projection={projection({ basis_days: 2 })} budget={null} />);
    const legend = screen.getByRole("list", { name: "Legend" });
    expect(within(legend).queryByText("Likely range")).toBeNull();
    expect(within(legend).queryByText(/Budget/)).toBeNull();
    expect(screen.getByText(/no reliable range/)).toBeInTheDocument();
  });

  it("with no history draws only what was spent and says it cannot project yet", () => {
    render(<CostTrendChart projection={projection({ basis_days: 0 })} budget={null} />);
    const legend = screen.getByRole("list", { name: "Legend" });
    expect(within(legend).queryByText("Projected")).toBeNull();
    expect(screen.getByText(/Not enough history yet to project/)).toBeInTheDocument();
  });

  it("says when some calls had no price, because the real cost is then higher", () => {
    render(<CostTrendChart projection={projection({ cost_incomplete: true })} budget={null} />);
    expect(screen.getByText(/no price are not counted, so the real cost is higher/)).toBeInTheDocument();
  });

  it("draws the chart even when the cost is under a tenth of a cent, on an axis of distinct figures", () => {
    render(<CostTrendChart projection={projection({ daily_cost_usd: [0, 0.00002], cost_usd: { low: 0, expected: 0.00002, high: 0.00002 }, month_to_date_cost_usd: 0.00002, basis_days: 0 })} budget={null} />);
    expect(screen.getByRole("img", { name: "Under a tenth of a cent spent so far this month." })).toBeInTheDocument();
    const labels = Array.from(document.querySelectorAll(".cost-chart__grid + .cost-chart__axis")).map((node) => node.textContent);
    expect(labels.length).toBeGreaterThan(2);
    expect(new Set(labels).size).toBe(labels.length); // never "$0.0000" at every line
    expect(screen.queryByText(/nothing worth drawing/)).toBeNull();
  });

  it("draws the chart when nothing was spent, flat on an axis up to a dollar", () => {
    render(<CostTrendChart projection={projection({ daily_cost_usd: [0, 0], cost_usd: { low: 0, expected: 0, high: 0 }, month_to_date_cost_usd: 0 })} budget={null} />);
    expect(screen.getByRole("img", { name: "No cost yet this month." })).toBeInTheDocument();
    expect(Array.from(document.querySelectorAll(".cost-chart__grid + .cost-chart__axis")).map((node) => node.textContent)).toEqual(["$0.00", "$0.25", "$0.50", "$0.75", "$1.00"]);
    expect(screen.getByRole("list", { name: "Legend" })).toBeInTheDocument();
  });

  it("draws a chart for a month with no days of cost recorded yet, without a dot for today", () => {
    render(<CostTrendChart projection={projection({ daily_cost_usd: [], cost_usd: { low: 0, expected: 0, high: 0 }, month_to_date_cost_usd: 0, basis_days: 0 })} budget={null} />);
    expect(screen.getByRole("img")).toBeInTheDocument();
    expect(document.querySelector(".cost-chart__today")).toBeNull();
  });

  it("draws nothing at all, not a chart that says there is no cost, when the API sent no series", () => {
    const { container } = render(<CostTrendChart projection={{ ...projection(), daily_cost_usd: undefined }} budget={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("gives the same numbers as a table, with the projected month-end as the last row", () => {
    render(<CostTrendChart projection={projection()} budget={null} />);
    const table = screen.getByRole("table", { name: "Cost per day this month, and the running total" });
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 10 + 1);
    const last = within(table).getAllByRole("row").at(-1)!;
    expect(last).toHaveTextContent("30 Nov (projected)");
    expect(last).toHaveTextContent("$30.00");
    expect(within(table).getByRole("row", { name: /4 Nov/ })).toHaveTextContent("$4.00");
  });

  it("shows a reading for the day under the pointer and hides it when the pointer leaves", () => {
    render(<CostTrendChart projection={projection()} budget={null} />);
    const svg = screen.getByRole("img");
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 760, height: 300, right: 760, bottom: 300, x: 0, y: 0, toJSON: () => ({}) });
    fireEvent.pointerMove(svg, { clientX: 62 }); // the left edge of the plot: the 1st
    expect(screen.getByText("1 Nov: $1.00 spent so far")).toBeInTheDocument();
    fireEvent.pointerMove(svg, { clientX: 744 }); // the right edge: the last day, projected
    expect(screen.getByText("30 Nov: about $30.00 ($20.00 to $40.00)")).toBeInTheDocument();
    fireEvent.pointerLeave(svg);
    expect(screen.queryByText(/30 Nov: about/)).toBeNull();
  });
});
