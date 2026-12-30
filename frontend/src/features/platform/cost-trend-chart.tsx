"use client";

import { useId, useMemo, useState, type PointerEvent } from "react";

import {
  actualArea,
  actualPath,
  bandPath,
  buildCostChart,
  chartSummary,
  dayAt,
  dayLabel,
  expectedPath,
  HEIGHT,
  MARGIN,
  methodText,
  readingAt,
  readingText,
  tickLabel,
  WIDTH,
  xOf,
  yOf
} from "@/lib/cost-chart";
import { formatUsd, type MonthProjection } from "@/lib/platform-usage";

export type ChartBudget = { monthly_budget_usd: number; mode: string } | null;

/** Cumulative cost this month: what has been spent (solid), where it is heading (dashed, with a shaded range once there are enough
 *  days of history) and, for one organization, the monthly budget. Answers one question: is spend under control, and where does the
 *  month end? Always the current month, whatever period the tables beside it show. Drawn as one SVG that scales to its box; the
 *  same numbers are in a table under it. */
export function CostTrendChart({ projection, budget, title = "Cost this month" }: { projection: MonthProjection; budget: ChartBudget; title?: string }) {
  const id = useId();
  // An API that predates the series sends none: draw nothing rather than a chart that says "no cost".
  const missing = projection.daily_cost_usd === undefined;
  const chart = useMemo(() => buildCostChart(projection, budget), [projection, budget]);
  const [hover, setHover] = useState<number | null>(null);

  const reading = hover === null ? null : readingAt(chart, hover);
  const summary = chartSummary(chart, projection);

  function move(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width > 0) setHover(dayAt(chart, (event.clientX - box.left) / box.width));
  }

  if (missing) return null;
  const step = chart.ticks.length > 1 ? chart.ticks[1] - chart.ticks[0] : 1;
  const xTicks = [1, 5, 10, 15, 20, 25].filter((day) => day <= chart.days);
  if (chart.days - xTicks[xTicks.length - 1] >= 4) xTicks.push(chart.days); // the last day, unless it would crowd the 25th
  const spent = chart.actual.at(-1) ?? 0;

  return (
    <section className="analytics-section cost-chart" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>{title}</h2>
      <figure className="cost-chart__figure">
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={summary} onPointerMove={move} onPointerLeave={() => setHover(null)}>
          {chart.ticks.map((tick) => (
            <g key={tick}>
              <line className="cost-chart__grid" x1={MARGIN.left} x2={WIDTH - MARGIN.right} y1={yOf(chart, tick)} y2={yOf(chart, tick)} />
              <text className="cost-chart__axis" x={MARGIN.left - 8} y={yOf(chart, tick) + 4} textAnchor="end">{tickLabel(tick, step)}</text>
            </g>
          ))}
          {xTicks.map((day) => <text key={day} className="cost-chart__axis" x={xOf(chart, day)} y={HEIGHT - 8} textAnchor="middle">{dayLabel(chart, day)}</text>)}

          {chart.band && <polygon className="cost-chart__band" points={bandPath(chart)} />}
          <polygon className="cost-chart__area" points={actualArea(chart)} />
          {chart.forecast && <polyline className="cost-chart__expected" points={expectedPath(chart)} fill="none" />}
          <polyline className="cost-chart__actual" points={actualPath(chart)} fill="none" />
          {chart.budget && (
            <g>
              <line className={`cost-chart__budget cost-chart__budget--${chart.budget.mode}`} x1={MARGIN.left} x2={WIDTH - MARGIN.right} y1={yOf(chart, chart.budget.amount)} y2={yOf(chart, chart.budget.amount)} />
              <text className="cost-chart__axis cost-chart__budget-label" x={WIDTH - MARGIN.right} y={yOf(chart, chart.budget.amount) - 6} textAnchor="end">Budget {formatUsd(chart.budget.amount)}</text>
            </g>
          )}
          {chart.actual.length > 0 && <circle className="cost-chart__today" cx={xOf(chart, chart.actual.length)} cy={yOf(chart, spent)} r={4.5} />}
          {reading && (
            <g>
              <line className="cost-chart__guide" x1={xOf(chart, reading.day)} x2={xOf(chart, reading.day)} y1={MARGIN.top} y2={HEIGHT - MARGIN.bottom} />
              <circle className={`cost-chart__dot cost-chart__dot--${reading.kind}`} cx={xOf(chart, reading.day)} cy={yOf(chart, reading.value)} r={4} />
            </g>
          )}
        </svg>
        {reading && <div className="cost-chart__tip" style={{ left: `${Math.min(88, Math.max(12, (xOf(chart, reading.day) / WIDTH) * 100))}%` }} aria-hidden="true">{readingText(chart, reading)}</div>}
        <figcaption>
          <ul className="cost-chart__legend" aria-label="Legend">
            <li><span className="cost-chart__key cost-chart__key--actual" />Spent so far</li>
            {chart.forecast && <li><span className="cost-chart__key cost-chart__key--expected" />Projected</li>}
            {chart.band && <li><span className="cost-chart__key cost-chart__key--band" />Likely range</li>}
            {chart.budget && <li><span className={`cost-chart__key cost-chart__key--budget cost-chart__key--${chart.budget.mode}`} />Budget{chart.budget.mode === "soft" ? " (soft)" : ""}</li>}
          </ul>
          <p className="analytics-note">{methodText(projection)}{projection.cost_incomplete ? " Calls to a model with no price are not counted, so the real cost is higher." : ""} Days are UTC.</p>
        </figcaption>
      </figure>
      <details className="cost-chart__numbers">
        <summary>Show the numbers</summary>
        <table className="usage-table">
          <caption className="sr-only">Cost per day this month, and the running total</caption>
          <thead><tr><th scope="col">Day</th><th scope="col" className="num">That day</th><th scope="col" className="num">Total so far</th></tr></thead>
          <tbody>
            {(projection.daily_cost_usd ?? []).map((cost, n) => <tr key={n} className="usage-row"><th scope="row">{dayLabel(chart, n + 1)}</th><td className="num">{formatUsd(cost)}</td><td className="num">{formatUsd(chart.actual[n])}</td></tr>)}
            {chart.forecast && <tr className="usage-row"><th scope="row">{dayLabel(chart, chart.days)} (projected)</th><td className="num" /><td className="num">{formatUsd(projection.cost_usd.expected)}</td></tr>}
          </tbody>
        </table>
      </details>
    </section>
  );
}
