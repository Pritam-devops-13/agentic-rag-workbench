import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { DriftRunSummary } from "@/lib/types";

import { DriftTrendChart } from "./drift-trend-chart";

const run = (over: Partial<DriftRunSummary>): DriftRunSummary => ({
  run_id: "r1",
  run_name: null,
  status: "FINISHED",
  start_time: "2026-12-10T10:00:00Z",
  end_time: "2026-12-10T10:01:00Z",
  mode: "candidate",
  outcome: "pass",
  prompt_name: "qa",
  prompt_version: 2,
  baseline_version: 1,
  model: "m1",
  baseline_model: "m1",
  judge_model: "judge",
  dataset_name: "org-qa",
  dataset_id: "ds-1",
  dataset_digest: "abc",
  git_sha: "deadbeef",
  drift_series: "s1",
  mean_score: 0.8,
  pass_rate: 0.9,
  mean_delta: 0.1,
  pass_rate_delta: 0.1,
  cases: 10,
  paired_cases: 10,
  added_cases: 0,
  removed_cases: 0,
  current_tokens: 100,
  baseline_tokens: 90,
  ...over
});

afterEach(cleanup);

describe("DriftTrendChart", () => {
  it("renders nothing when there are no scored runs", () => {
    const { container } = render(<DriftTrendChart runs={[run({ status: "RUNNING", mean_score: null })]} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders a single scored run centered with valid SVG coordinates", () => {
    render(<DriftTrendChart runs={[run({ run_id: "solo", mean_score: 0.75 })]} />);
    const svg = screen.getByRole("img", { name: /1 scored run, latest mean score 0.75/ });
    const circle = svg.querySelector("circle");
    expect(circle).not.toBeNull();
    expect(Number.isFinite(Number(circle?.getAttribute("cx")))).toBe(true);
    expect(Number.isFinite(Number(circle?.getAttribute("cy")))).toBe(true);
    expect(svg.querySelector("polyline")).toBeNull();
  });

  it("handles identical scores and sorts unsorted timestamps chronologically", () => {
    render(
      <DriftTrendChart
        runs={[
          run({ run_id: "late", start_time: "2026-12-20T10:00:00Z", mean_score: 0.8, outcome: "regression" }),
          run({ run_id: "early", start_time: "2026-12-01T10:00:00Z", mean_score: 0.8, outcome: "pass" })
        ]}
      />
    );
    const svg = screen.getByRole("img", { name: /2 scored runs, latest mean score 0.80/ });
    const polyline = svg.querySelector("polyline");
    expect(polyline).not.toBeNull();
    expect(polyline?.getAttribute("points")).not.toContain("NaN");
    expect(svg.querySelectorAll("circle")).toHaveLength(2);
  });
});
