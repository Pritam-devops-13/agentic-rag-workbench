import { formatUsd, type MonthProjection } from "@/lib/platform-usage";

/** The geometry and wording of the cumulative cost chart (this month: spend so far, where it is heading, and the budget). Pure, so
 *  the maths is tested on its own; the component only draws what this returns.
 *
 *  The forecast is the platform's own month projection, drawn as a cone: from today's spend, a line at the average daily rate of
 *  the last full days (expected), and lines at that rate plus and minus its day-to-day spread (the band). That is exactly how the
 *  month-end figures are made, so the chart and the numbers cannot disagree. */

/** The band needs a spread to mean something: with fewer full days than this it is not drawn (one day has no spread at all). */
export const MIN_BAND_DAYS = 3;

/** A tenth of a cent: the smallest scale the chart is drawn on. Below it the axis would read "$0.0000" at every line, and a few thousandths of
 *  a cent would be stretched to the top of the chart as if it were a climb; on this scale they sit at the bottom, where they belong. */
export const TINY = 0.001;

export const WIDTH = 760;
export const HEIGHT = 300;
export const MARGIN = { top: 14, right: 16, bottom: 30, left: 62 };

export type ForecastPoint = { day: number; low: number; expected: number; high: number };

export type CostChart = {
  month: string;
  /** Days in the month. */
  days: number;
  /** Cumulative spend at the end of each day so far (index 0 is the 1st). */
  actual: number[];
  /** From today to the last day of the month, or null when there is no rate to project (no full day of history yet). */
  forecast: ForecastPoint[] | null;
  /** Whether the low-to-high band is drawn (enough days for a spread). */
  band: boolean;
  budget: { amount: number; mode: string } | null;
  yMax: number;
  ticks: number[];
  /** No spend this month and none projected: the chart is drawn, flat, on a scale of a dollar. */
  empty: boolean;
  /** Some, but under a tenth of a cent: the chart is drawn on a scale of a tenth of a cent. */
  tiny: boolean;
};

/** Round-number axis ticks from 0 up to at least ``max``: about ``count`` steps of 1, 2, 2.5 or 5 times a power of ten. */
export function niceTicks(max: number, count = 4): number[] {
  if (!(max > 0)) return [0];
  const rough = max / count;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((s) => s >= rough) ?? 10 * magnitude;
  const ticks: number[] = [];
  for (let value = 0; value < max + step * 0.999; value += step) ticks.push(Math.round(value * 1e8) / 1e8);
  return ticks;
}

/** A tick as dollars, with only as many decimals as the step needs ("$40", "$2.50", "$0.0025"). */
export function tickLabel(value: number, step: number): string {
  const whole = (n: number) => Math.abs(n - Math.round(n)) < 1e-9;
  const decimals = whole(step) ? 0 : whole(step * 100) ? 2 : 4;
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(value);
}

const round = (value: number) => Math.round(value * 1e6) / 1e6;

export function buildCostChart(projection: MonthProjection, budget: { monthly_budget_usd: number; mode: string } | null): CostChart {
  const daily = projection.daily_cost_usd ?? [];
  const today = daily.length;
  const remaining = projection.remaining_days;
  const days = today + remaining;
  let running = 0;
  const actual = daily.map((cost) => { running += cost; return round(running); });
  const spent = actual.at(-1) ?? 0;

  let forecast: ForecastPoint[] | null = null;
  if (today > 0 && remaining > 0 && projection.basis_days > 0) {
    const slope = (value: number) => (value - spent) / remaining;
    const rate = { low: slope(projection.cost_usd.low), expected: slope(projection.cost_usd.expected), high: slope(projection.cost_usd.high) };
    forecast = Array.from({ length: remaining + 1 }, (_, k) => ({ day: today + k, low: round(spent + rate.low * k), expected: round(spent + rate.expected * k), high: round(spent + rate.high * k) }));
  }
  const band = forecast !== null && projection.basis_days >= MIN_BAND_DAYS;

  const top = Math.max(spent, forecast ? (band ? forecast.at(-1)!.high : forecast.at(-1)!.expected) : 0, budget?.monthly_budget_usd ?? 0);
  // The chart is always drawn, whatever there is to draw: nothing is drawn against a dollar, and a tiny cost against a tenth of a cent.
  const ticks = niceTicks(top <= 0 ? 1 : Math.max(top, TINY));
  const reached = Math.max(spent, forecast?.at(-1)?.expected ?? 0);
  return {
    month: projection.month,
    days,
    actual,
    forecast,
    band,
    budget: budget ? { amount: budget.monthly_budget_usd, mode: budget.mode } : null,
    yMax: ticks.at(-1) ?? 0,
    ticks,
    empty: reached === 0,
    tiny: reached > 0 && reached < TINY,
  };
}

// ── drawing ──────────────────────────────────────────────────────────────────

const innerWidth = WIDTH - MARGIN.left - MARGIN.right;
const innerHeight = HEIGHT - MARGIN.top - MARGIN.bottom;

/** The x of a day of the month (the 1st at the left edge, the last day at the right). */
export const xOf = (chart: CostChart, day: number): number => MARGIN.left + (chart.days <= 1 ? 0 : ((day - 1) / (chart.days - 1)) * innerWidth);
export const yOf = (chart: CostChart, value: number): number => MARGIN.top + innerHeight - (chart.yMax > 0 ? (value / chart.yMax) * innerHeight : 0);

const point = (chart: CostChart, day: number, value: number) => `${xOf(chart, day).toFixed(1)},${yOf(chart, value).toFixed(1)}`;

/** ``points`` attribute of the solid line of spend so far. */
export const actualPath = (chart: CostChart): string => chart.actual.map((value, n) => point(chart, n + 1, value)).join(" ");

/** The dashed expected line from today to the end of the month ("" when there is no forecast). */
export const expectedPath = (chart: CostChart): string => (chart.forecast ?? []).map((p) => point(chart, p.day, p.expected)).join(" ");

/** The closed outline of the low-to-high band ("" when it is not drawn). */
export function bandPath(chart: CostChart): string {
  if (!chart.band || !chart.forecast) return "";
  return [...chart.forecast.map((p) => point(chart, p.day, p.high)), ...[...chart.forecast].reverse().map((p) => point(chart, p.day, p.low))].join(" ");
}

/** The area under the solid line, closed along the bottom (for a light fill). */
export function actualArea(chart: CostChart): string {
  if (chart.actual.length === 0) return "";
  const base = yOf(chart, 0).toFixed(1);
  return `${xOf(chart, 1).toFixed(1)},${base} ${actualPath(chart)} ${xOf(chart, chart.actual.length).toFixed(1)},${base}`;
}

/** The day of the month nearest to a horizontal position given as a fraction (0 to 1) of the chart's width. */
export function dayAt(chart: CostChart, fraction: number): number {
  const x = fraction * WIDTH;
  const day = Math.round(1 + ((x - MARGIN.left) / innerWidth) * (chart.days - 1));
  return Math.min(chart.days, Math.max(1, day));
}

export type DayReading = { day: number; kind: "actual" | "projected"; value: number; low?: number; high?: number };

/** What the chart says about one day: the spend so far for a day that has passed, the projection for one still to come. */
export function readingAt(chart: CostChart, day: number): DayReading | null {
  if (day >= 1 && day <= chart.actual.length) return { day, kind: "actual", value: chart.actual[day - 1] };
  const found = chart.forecast?.find((p) => p.day === day);
  return found ? { day, kind: "projected", value: found.expected, ...(chart.band ? { low: found.low, high: found.high } : {}) } : null;
}

const monthName = (month: string) => new Date(`${month}-01T00:00:00Z`).toLocaleDateString("en-GB", { month: "short", timeZone: "UTC" });
export const dayLabel = (chart: CostChart, day: number): string => `${day} ${monthName(chart.month)}`;

export function readingText(chart: CostChart, reading: DayReading): string {
  const when = dayLabel(chart, reading.day);
  if (reading.kind === "actual") return `${when}: ${formatUsd(reading.value)} spent so far`;
  return reading.low !== undefined && reading.high !== undefined ? `${when}: about ${formatUsd(reading.value)} (${formatUsd(reading.low)} to ${formatUsd(reading.high)})` : `${when}: about ${formatUsd(reading.value)}`;
}

/** The whole chart in a sentence, for anyone who cannot see it. */
export function chartSummary(chart: CostChart, projection: MonthProjection): string {
  if (chart.empty) return "No cost yet this month.";
  if (chart.tiny) return "Under a tenth of a cent spent so far this month.";
  const spent = chart.actual.at(-1) ?? 0;
  const parts = [`${formatUsd(spent)} spent so far this month.`];
  if (chart.forecast) {
    parts.push(chart.band
      ? `Projected month-end ${formatUsd(projection.cost_usd.expected)}, between ${formatUsd(projection.cost_usd.low)} and ${formatUsd(projection.cost_usd.high)}.`
      : `Projected month-end about ${formatUsd(projection.cost_usd.expected)}. Too few days of history for a range.`);
  } else if (projection.remaining_days > 0) {
    parts.push("Not enough history yet to project the month-end.");
  }
  if (chart.budget) parts.push(`Monthly budget ${formatUsd(chart.budget.amount)} (${chart.budget.mode === "hard" ? "requests are refused when it is used up" : "soft: only flagged"}).`);
  return parts.join(" ");
}

/** One sentence on how the projection is made, shown under the chart; it changes with how much history there is. */
export function methodText(projection: MonthProjection): string {
  if (projection.basis_days === 0) return "Not enough history yet to project: only the cost so far is drawn.";
  const days = `${projection.basis_days} full ${projection.basis_days === 1 ? "day" : "days"}`;
  const base = `Projected from the average of the last ${days}, continued for the ${projection.remaining_days} days still to come.`;
  return projection.basis_days >= MIN_BAND_DAYS
    ? `${base} The shaded range is that average plus and minus its day-to-day spread. It is a trend, not a forecast.`
    : `${base} With so few days there is no reliable range, so none is drawn: treat it as a rough guide.`;
}
