"use client";

import { useId, useMemo, useState, type PointerEvent } from "react";

import type { DriftRunSummary } from "@/lib/types";

const WIDTH = 680;
const HEIGHT = 220;
const MARGIN = { top: 20, right: 20, bottom: 32, left: 48 };
const PLOT_W = WIDTH - MARGIN.left - MARGIN.right;
const PLOT_H = HEIGHT - MARGIN.top - MARGIN.bottom;
const Y_TICKS = [0, 0.25, 0.5, 0.75, 1];

type Point = {
  run: DriftRunSummary;
  score: number;
  x: number;
  y: number;
  label: string;
};

function formatShortTime(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function versionLabel(run: DriftRunSummary): string {
  if (run.prompt_version !== null && run.baseline_version !== null && run.prompt_version !== run.baseline_version) {
    return `v${run.baseline_version} → v${run.prompt_version}`;
  }
  return run.prompt_version !== null ? `v${run.prompt_version}` : "—";
}

/** Plots mean_score (0..1) chronologically across scored prompt-drift runs.
 *  Handles 0 runs, 1 run, identical scores, and unsorted timestamps without divide-by-zero. */
export function DriftTrendChart({ runs, title = "Mean score trend" }: { runs: DriftRunSummary[]; title?: string }) {
  const id = useId();
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);

  const points = useMemo<Point[]>(() => {
    const scored = runs
      .filter((r): r is DriftRunSummary & { mean_score: number } => r.mean_score !== null && Number.isFinite(r.mean_score))
      .slice()
      .sort((a, b) => {
        const ta = a.start_time ? Date.parse(a.start_time) : 0;
        const tb = b.start_time ? Date.parse(b.start_time) : 0;
        if (ta !== tb) return ta - tb;
        return a.run_id.localeCompare(b.run_id);
      });

    if (scored.length === 0) return [];
    const span = scored.length > 1 ? scored.length - 1 : 1;
    return scored.map((run, idx) => {
      const clamped = Math.max(0, Math.min(1, run.mean_score));
      const x = scored.length === 1 ? MARGIN.left + PLOT_W / 2 : MARGIN.left + (idx / span) * PLOT_W;
      const y = MARGIN.top + (1 - clamped) * PLOT_H;
      return {
        run,
        score: clamped,
        x,
        y,
        label: formatShortTime(run.start_time)
      };
    });
  }, [runs]);

  if (points.length === 0) {
    return null;
  }

  const line = points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const active = hoverIndex !== null && points[hoverIndex] ? points[hoverIndex] : null;
  const summary = `${title}: ${points.length} scored run${points.length === 1 ? "" : "s"}, latest mean score ${points[points.length - 1].score.toFixed(2)}.`;

  function handleMove(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width <= 0 || points.length === 0) return;
    const svgX = ((event.clientX - box.left) / box.width) * WIDTH;
    let best = 0;
    let bestDist = Math.abs(points[0].x - svgX);
    for (let i = 1; i < points.length; i += 1) {
      const dist = Math.abs(points[i].x - svgX);
      if (dist < bestDist) {
        best = i;
        bestDist = dist;
      }
    }
    setHoverIndex(best);
  }

  return (
    <section className="analytics-section cost-chart" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{title}</h3>
      <figure className="cost-chart__figure">
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={summary} onPointerMove={handleMove} onPointerLeave={() => setHoverIndex(null)}>
          {Y_TICKS.map((tick) => {
            const y = MARGIN.top + (1 - tick) * PLOT_H;
            return (
              <g key={tick}>
                <line className="cost-chart__grid" x1={MARGIN.left} x2={WIDTH - MARGIN.right} y1={y} y2={y} />
                <text className="cost-chart__axis" x={MARGIN.left - 8} y={y + 4} textAnchor="end">
                  {tick.toFixed(2)}
                </text>
              </g>
            );
          })}
          {points.length > 1 && <polyline className="cost-chart__actual" points={line} fill="none" />}
          {points.map((p) => (
            <circle
              key={p.run.run_id}
              className={p.run.outcome === "regression" ? "cost-chart__dot" : "cost-chart__today"}
              cx={p.x}
              cy={p.y}
              r={active?.run.run_id === p.run.run_id ? 6 : 4}
              fill={p.run.outcome === "regression" ? "#b42318" : undefined}
            />
          ))}
          <text className="cost-chart__axis" x={points[0].x} y={HEIGHT - 8} textAnchor={points.length === 1 ? "middle" : "start"}>
            {points[0].label}
          </text>
          {points.length > 1 && (
            <text className="cost-chart__axis" x={points[points.length - 1].x} y={HEIGHT - 8} textAnchor="end">
              {points[points.length - 1].label}
            </text>
          )}
        </svg>
        {active && (
          <div className="cost-chart__tip" style={{ left: `${Math.min(86, Math.max(14, (active.x / WIDTH) * 100))}%` }} aria-hidden="true">
            {active.run.prompt_name ?? "prompt"} {versionLabel(active.run)} · {active.score.toFixed(2)} ({active.run.outcome ?? active.run.status})
          </div>
        )}
        <figcaption>
          <p className="analytics-note">Red points mark regressions; scores are bounded to 0.00–1.00 across chronological finished runs.</p>
        </figcaption>
      </figure>
      <details className="cost-chart__numbers">
        <summary>Show the numbers</summary>
        <table className="usage-table">
          <caption className="sr-only">Mean score by run in chronological order</caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Prompt</th>
              <th scope="col">Version</th>
              <th scope="col" className="num">Mean score</th>
              <th scope="col" className="num">Delta</th>
              <th scope="col">Outcome</th>
            </tr>
          </thead>
          <tbody>
            {points.map((p) => (
              <tr key={p.run.run_id} className="usage-row">
                <th scope="row">{p.label}</th>
                <td>{p.run.prompt_name ?? "—"}</td>
                <td>{versionLabel(p.run)}</td>
                <td className="num">{p.score.toFixed(2)}</td>
                <td className="num">{p.run.mean_delta === null ? "—" : `${p.run.mean_delta > 0 ? "+" : ""}${p.run.mean_delta.toFixed(2)}`}</td>
                <td>{p.run.outcome ?? p.run.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}
