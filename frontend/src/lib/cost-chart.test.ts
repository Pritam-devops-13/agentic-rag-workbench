import { describe, expect, it } from "vitest";

import { actualPath, bandPath, buildCostChart, chartSummary, dayAt, expectedPath, methodText, MIN_BAND_DAYS, niceTicks, readingAt, readingText, tickLabel, WIDTH, xOf, yOf } from "@/lib/cost-chart";
import type { MonthProjection } from "@/lib/platform-usage";

/** 10 days into a 30-day month, $1 a day so far; the projection continues at $1 a day (± $0.50). */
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

describe("niceTicks", () => {
  it.each([
    [0, [0]],
    [9.4, [0, 2.5, 5, 7.5, 10]],
    [100, [0, 25, 50, 75, 100]],
    [0.004, [0, 0.001, 0.002, 0.003, 0.004]]
  ])("for %s", (max, expected) => expect(niceTicks(max)).toEqual(expected));

  it("always reaches at least the maximum", () => {
    for (const max of [0.0037, 1.3, 7, 83, 1234, 56789]) expect(niceTicks(max).at(-1)!).toBeGreaterThanOrEqual(max);
  });
});

describe("tickLabel", () => {
  it.each([[40, 10, "$40"], [2.5, 2.5, "$2.50"], [0.25, 0.05, "$0.25"], [0.0025, 0.0005, "$0.0025"], [0.001, 0.001, "$0.0010"]])("%s at step %s", (value, step, text) => expect(tickLabel(value, step)).toBe(text));
});

describe("a cost too small, or none: the chart is still drawn, on a scale that fits", () => {
  const tiny = (daily: number[], over: Partial<MonthProjection> = {}) => projection({ daily_cost_usd: daily, month_to_date_cost_usd: daily.reduce((a, b) => a + b, 0), basis_days: 0, cost_usd: { low: 0, expected: 0, high: 0 }, ...over });
  const labelsOf = (chart: ReturnType<typeof buildCostChart>) => chart.ticks.map((tick) => tickLabel(tick, chart.ticks[1] - chart.ticks[0]));

  it("uses a scale of a tenth of a cent under that, with distinct figures on the axis (never $0.0000 at every line)", () => {
    const p = tiny([0, 0.00002]);
    const chart = buildCostChart(p, null);
    expect(chart.tiny).toBe(true);
    expect(chart.empty).toBe(false);
    expect(chart.yMax).toBeGreaterThanOrEqual(0.001);
    expect(new Set(labelsOf(chart)).size).toBe(chart.ticks.length);
    expect(chartSummary(chart, p)).toBe("Under a tenth of a cent spent so far this month.");
  });

  it("keeps a tiny cost at the bottom, where it belongs, not stretched to the top as if it were a climb", () => {
    const chart = buildCostChart(tiny([0, 0.00002]), null);
    expect(yOf(chart, 0) - yOf(chart, 0.00002)).toBeLessThan(10); // pixels of a 300-pixel chart
  });

  it("uses a scale of a dollar when nothing was spent, so the flat line sits on a chart that reads like any other", () => {
    const chart = buildCostChart(tiny([0, 0]), null);
    expect(chart.empty).toBe(true);
    expect(chart.tiny).toBe(false);
    expect(chart.ticks).toEqual([0, 0.25, 0.5, 0.75, 1]);
    expect(labelsOf(chart)).toEqual(["$0.00", "$0.25", "$0.50", "$0.75", "$1.00"]);
  });

  it("uses the budget as the scale when there is one, however small the spend", () => {
    const chart = buildCostChart(tiny([0, 0.00002]), { monthly_budget_usd: 5, mode: "hard" });
    expect(chart.yMax).toBeGreaterThanOrEqual(5);
  });

  it("is drawn from a tenth of a cent up on a scale of its own, with distinct figures", () => {
    const chart = buildCostChart(tiny([0, 0.001]), null);
    expect(chart.tiny).toBe(false);
    expect(new Set(labelsOf(chart)).size).toBe(chart.ticks.length);
  });

  it("copes with a series that has no days yet", () => {
    const chart = buildCostChart(tiny([]), null);
    expect(chart.actual).toEqual([]);
    expect(chart.empty).toBe(true);
    expect(actualPath(chart)).toBe("");
  });
});

describe("buildCostChart", () => {
  it("accumulates the daily costs, the 1st first", () => {
    const chart = buildCostChart(projection({ daily_cost_usd: [1, 2, 0, 3] }), null);
    expect(chart.actual).toEqual([1, 3, 3, 6]);
    expect(chart.days).toBe(4 + 20);
  });

  it("continues from today's spend to the month-end figures the platform gave, exactly", () => {
    const chart = buildCostChart(projection(), null);
    const last = chart.forecast!.at(-1)!;
    expect(chart.forecast![0]).toEqual({ day: 10, low: 10, expected: 10, high: 10 });
    expect(last).toEqual({ day: 30, low: 20, expected: 30, high: 40 });
    expect(chart.forecast).toHaveLength(21);
    expect(chart.forecast![10]).toEqual({ day: 20, low: 15, expected: 20, high: 25 }); // the cone widens in a straight line
  });

  it("draws the range only with enough days of history for a spread", () => {
    expect(buildCostChart(projection({ basis_days: MIN_BAND_DAYS }), null).band).toBe(true);
    expect(buildCostChart(projection({ basis_days: MIN_BAND_DAYS - 1 }), null).band).toBe(false);
    expect(buildCostChart(projection({ basis_days: 1 }), null).forecast).not.toBeNull();
  });

  it("projects nothing with no full day of history, or on the last day of the month", () => {
    expect(buildCostChart(projection({ basis_days: 0 }), null).forecast).toBeNull();
    expect(buildCostChart(projection({ remaining_days: 0, daily_cost_usd: Array.from({ length: 30 }, () => 1) }), null).forecast).toBeNull();
  });

  it("is empty with no spend and none projected, but not with spend only", () => {
    const quiet = projection({ daily_cost_usd: [0, 0, 0], cost_usd: { low: 0, expected: 0, high: 0 }, month_to_date_cost_usd: 0 });
    expect(buildCostChart(quiet, null).empty).toBe(true);
    expect(buildCostChart(projection({ basis_days: 0 }), null).empty).toBe(false);
  });

  it("makes room for the budget line when it is higher than everything else", () => {
    const chart = buildCostChart(projection(), { monthly_budget_usd: 500, mode: "hard" });
    expect(chart.yMax).toBeGreaterThanOrEqual(500);
    expect(chart.budget).toEqual({ amount: 500, mode: "hard" });
  });

  it("makes room for the top of the range, not just the expected figure", () => {
    expect(buildCostChart(projection(), null).yMax).toBeGreaterThanOrEqual(40);
    expect(buildCostChart(projection({ basis_days: 1 }), null).yMax).toBeGreaterThanOrEqual(30);
  });

  it("survives an API that sends no series", () => {
    const chart = buildCostChart({ ...projection(), daily_cost_usd: undefined }, null);
    expect(chart.actual).toEqual([]);
    expect(chart.empty).toBe(true);
  });
});

describe("drawing", () => {
  const chart = buildCostChart(projection(), { monthly_budget_usd: 50, mode: "soft" });

  it("puts the 1st at the left edge and the last day at the right, and a bigger value higher up", () => {
    expect(xOf(chart, 1)).toBeLessThan(xOf(chart, 2));
    expect(xOf(chart, 30)).toBeLessThan(WIDTH);
    expect(yOf(chart, 40)).toBeLessThan(yOf(chart, 10));
    expect(yOf(chart, 0)).toBeGreaterThan(yOf(chart, 1));
  });

  it("draws one point per day so far, and a closed band around the projection", () => {
    expect(actualPath(chart).split(" ")).toHaveLength(10);
    expect(expectedPath(chart).split(" ")).toHaveLength(21);
    expect(bandPath(chart).split(" ")).toHaveLength(42); // along the top, back along the bottom
  });

  it("draws no band and no dashed line when there is nothing to project", () => {
    const none = buildCostChart(projection({ basis_days: 0 }), null);
    expect(expectedPath(none)).toBe("");
    expect(bandPath(none)).toBe("");
    const rough = buildCostChart(projection({ basis_days: 2 }), null);
    expect(expectedPath(rough)).not.toBe("");
    expect(bandPath(rough)).toBe("");
  });

  it("finds the day under the pointer and keeps it inside the month", () => {
    expect(dayAt(chart, 0)).toBe(1);
    expect(dayAt(chart, 1)).toBe(30);
    const middle = dayAt(chart, xOf(chart, 15) / WIDTH);
    expect(middle).toBe(15);
  });

  it("reads a day that has passed as spend so far and one to come as a projection with its range", () => {
    expect(readingAt(chart, 4)).toEqual({ day: 4, kind: "actual", value: 4 });
    expect(readingAt(chart, 20)).toEqual({ day: 20, kind: "projected", value: 20, low: 15, high: 25 });
    expect(readingText(chart, readingAt(chart, 4)!)).toBe("4 Nov: $4.00 spent so far");
    expect(readingText(chart, readingAt(chart, 20)!)).toBe("20 Nov: about $20.00 ($15.00 to $25.00)");
  });

  it("gives a projected day with no range when there is none to give", () => {
    const rough = buildCostChart(projection({ basis_days: 2 }), null);
    expect(readingText(rough, readingAt(rough, 20)!)).toBe("20 Nov: about $20.00");
  });
});

describe("wording", () => {
  it("summarises the chart for anyone who cannot see it", () => {
    const text = chartSummary(buildCostChart(projection(), { monthly_budget_usd: 50, mode: "hard" }), projection());
    expect(text).toContain("$10.00 spent so far this month.");
    expect(text).toContain("Projected month-end $30.00, between $20.00 and $40.00.");
    expect(text).toContain("Monthly budget $50.00 (requests are refused when it is used up).");
  });

  it("does not claim a range it did not draw", () => {
    const p = projection({ basis_days: 2 });
    expect(chartSummary(buildCostChart(p, null), p)).toContain("Too few days of history for a range.");
  });

  it("says plainly when there is no history to project from", () => {
    const p = projection({ basis_days: 0 });
    expect(chartSummary(buildCostChart(p, null), p)).toContain("Not enough history yet to project the month-end.");
    expect(methodText(p)).toContain("Not enough history yet");
  });

  it("says how the projection was made and what the range is, and warns when it is rough", () => {
    expect(methodText(projection())).toContain("average of the last 7 full days");
    expect(methodText(projection())).toContain("plus and minus its day-to-day spread");
    expect(methodText(projection({ basis_days: 1 }))).toContain("last 1 full day,");
    expect(methodText(projection({ basis_days: 2 }))).toContain("rough guide");
  });
});
