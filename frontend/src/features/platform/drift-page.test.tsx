import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type {
  CiGateListResponse,
  DriftRunList,
  DriftRunReport,
  OrgEvalRunList,
  PlatformDriftOverview
} from "@/lib/types";

import PlatformDriftPage from "./drift-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const overview: PlatformDriftOverview = {
  organizations: [
    {
      org_id: "org_BBB222",
      name: "<script>alert(1)</script> Beta Corp",
      is_platform: false,
      policies: 1,
      gated_policies: 1,
      scheduled_policies: 1,
      passing: 0,
      regressions: 1,
      inconclusive: 0,
      baseline: 0,
      never_run: 0,
      lowest_mean_score: 0.4,
      worst_delta: -0.35,
      last_eval_at: "2026-12-20T06:00:00Z"
    }
  ],
  policies: [
    {
      tenant_id: "org_BBB222",
      prompt_name: "qa",
      dataset_id: "ds-1",
      dataset_name: "org-qa",
      gate_enabled: true,
      evaluation_schedule: "daily",
      model: null,
      last_eval_job_id: "j1",
      last_eval_run_id: "run-2",
      last_eval_outcome: "regression",
      last_eval_mean_score: 0.4,
      last_eval_delta: -0.35,
      last_eval_at: "2026-12-20T06:00:00Z",
      next_run_at: "2026-12-21T06:00:00Z"
    }
  ],
  names_complete: false,
  judge_configured: false,
  truncated: false
};

const runList: DriftRunList = {
  org_id: "org_BBB222",
  org_name: "<script>alert(1)</script> Beta Corp",
  workspace: "org-bbb222",
  experiment_state: "active",
  runs: [
    {
      run_id: "run-2",
      run_name: "qa:v2",
      status: "FINISHED",
      start_time: "2026-12-20T06:00:00Z",
      end_time: "2026-12-20T06:01:00Z",
      mode: "candidate",
      outcome: "regression",
      prompt_name: "qa",
      prompt_version: 2,
      baseline_version: 1,
      model: "m2",
      baseline_model: "m1",
      judge_model: "judge",
      dataset_name: "org-qa",
      dataset_id: "ds-1",
      dataset_digest: "d1",
      git_sha: "abc",
      drift_series: "s1",
      mean_score: 0.4,
      pass_rate: 0.5,
      mean_delta: -0.35,
      pass_rate_delta: -0.25,
      cases: 4,
      paired_cases: 4,
      added_cases: 0,
      removed_cases: 0,
      current_tokens: 100,
      baseline_tokens: 90
    }
  ],
  prompts: ["qa"],
  datasets: ["org-qa"],
  mixed_datasets: true,
  mixed_models: true,
  truncated: true
};

const report: DriftRunReport = {
  org_id: "org_BBB222",
  org_name: "<script>alert(1)</script> Beta Corp",
  workspace: "org-bbb222",
  run: runList.runs[0],
  previous_run_id: "run-1",
  pending_review: 1,
  reasons: ["Mean score regressed on the paired cases."],
  resolved_models: ["m2"],
  resolved_judge_models: ["judge"],
  cases: [
    { case_id: "caseabcdef123456", match: "paired", current_score: 0.2, baseline_score: 1.0, delta: -0.8 },
    { case_id: "case999999999999", match: "current_only", current_score: 1.0, baseline_score: null, delta: null }
  ]
};

const agentEvals: OrgEvalRunList = {
  org_id: "org_BBB222",
  org_name: "Beta Corp",
  workspace: "org-bbb222",
  kind: "agents",
  experiment_name: "experiment-eval-agents",
  experiment_state: "active",
  runs: [
    {
      run_id: "a1",
      run_name: "eval-support-v2",
      kind: "agents",
      status: "FINISHED",
      start_time: "2026-12-20T05:00:00Z",
      end_time: "2026-12-20T05:01:00Z",
      subject: "support",
      version: 2,
      baseline_version: 1,
      primary_metric_name: "candidate.mean_score",
      primary_metric_value: 0.72,
      delta: -0.08,
      incomplete: true,
      metrics: { "candidate.mean_score": 0.72, "candidate.pass_rate": 0.8 },
      params: { agent: "support", version: "2", questions: "10" },
      tags: { model: "gpt-test" },
      warnings: ["Partial run (4/10 questions evaluated — likely token-capped)."],
      metrics_truncated: false
    }
  ],
  subjects: ["support", "billing"],
  mixed_subjects: true,
  truncated: false
};

const retrievalEvals: OrgEvalRunList = {
  org_id: "org_BBB222",
  org_name: "Beta Corp",
  workspace: "org-bbb222",
  kind: "retrieval",
  experiment_name: "experiment-eval-retrieval",
  experiment_state: "active",
  runs: [
    {
      run_id: "ret1",
      run_name: "retrieval-eval",
      kind: "retrieval",
      status: "FINISHED",
      start_time: "2026-12-20T04:00:00Z",
      end_time: "2026-12-20T04:01:00Z",
      subject: null,
      version: null,
      baseline_version: null,
      primary_metric_name: "mrr",
      primary_metric_value: 0.7,
      delta: null,
      incomplete: false,
      metrics: { mrr: 0.7, recall: 0.8 },
      params: { k: "10", limit: "5", query_count: "15" },
      tags: {},
      warnings: ["k (10) exceeds retrieval limit (5); truncation occurred before scoring."],
      metrics_truncated: true
    }
  ],
  subjects: [],
  mixed_subjects: false,
  truncated: false
};

const ciGateResponse: CiGateListResponse = {
  latest: {
    id: 2,
    git_sha: "abcdef1234567890",
    branch: "main",
    status: "pass",
    github_run_id: "555",
    created_at: "2026-12-20T07:00:00Z",
    suites: [
      { name: "scorers", status: "pass", metrics: { "factuality/mean": 0.41 }, failures: [], notes: [], seconds: 1.2 },
      { name: "guardrails", status: "pass", metrics: { injection_recall: 1.0 }, failures: [], notes: [], seconds: 0.1 },
      { name: "retrieval", status: "pass", metrics: { mrr: 0.772, recall_at_5: 0.933 }, failures: [], notes: [], seconds: 0.3 },
      { name: "faithfulness", status: "pass", metrics: { grounded_mean_score: 1.0 }, failures: [], notes: [], seconds: 0.1 },
      { name: "tool_correctness", status: "pass", metrics: { mean_correctness_score: 0.9 }, failures: [], notes: [], seconds: 0.1 }
    ]
  },
  runs: [
    {
      id: 2,
      git_sha: "abcdef1234567890",
      branch: "main",
      status: "pass",
      github_run_id: "555",
      created_at: "2026-12-20T07:00:00Z",
      suites: [
        { name: "retrieval", status: "pass", metrics: { mrr: 0.772 }, failures: [], notes: [], seconds: 0.3 },
        { name: "faithfulness", status: "pass", metrics: { grounded_mean_score: 1.0 }, failures: [], notes: [], seconds: 0.1 }
      ]
    }
  ],
  suite_names: ["faithfulness", "guardrails", "retrieval", "scorers", "tool_correctness"],
  truncated: false
};

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("PlatformDriftPage", () => {
  it("loads overview, drills into prompt drift with numeric-only diffs, safely escapes metadata, and switches org eval tabs", async () => {
    apiRequest.mockImplementation((path: string) => {
      if (path === "/platform/drift/overview") return Promise.resolve(overview);
      if (path.startsWith("/platform/drift/organizations/org_BBB222/runs?")) return Promise.resolve(runList);
      if (path === "/platform/drift/organizations/org_BBB222/runs/run-2") return Promise.resolve(report);
      if (path.startsWith("/platform/drift/organizations/org_BBB222/evals?kind=agents")) return Promise.resolve(agentEvals);
      if (path.startsWith("/platform/drift/organizations/org_BBB222/evals?kind=retrieval")) return Promise.resolve(retrievalEvals);
      return Promise.reject(new Error(`Unexpected: ${path}`));
    });

    render(<PlatformDriftPage />);
    expect(await screen.findByText("<script>alert(1)</script> Beta Corp")).toBeInTheDocument();
    expect(document.querySelector("script")).toBeNull();
    expect(screen.getByText(/No judge model is configured/)).toBeInTheDocument();
    expect(screen.getByText(/Organization display names could not be loaded/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Inspect evaluations" }));
    expect((await screen.findAllByText("v1 → v2")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/multiple datasets or dataset IDs/)).toBeInTheDocument();
    expect(screen.getByText(/multiple generation or judge models/)).toBeInTheDocument();
    expect(screen.getByText(/Run history was capped/)).toBeInTheDocument();
    expect(screen.getByText(/CI quality gate scores/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "regression" } });
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith(expect.stringContaining("outcome=regression"))
    );

    fireEvent.click(screen.getByRole("button", { name: "Inspect scores" }));
    expect(await screen.findByText(/withheld from the platform console to protect tenant data/)).toBeInTheDocument();
    expect(screen.getByText("caseabcdef12")).toBeInTheDocument();
    expect(screen.getByText("Current only")).toBeInTheDocument();

    // Agent eval gate tab: partial run warning, mixed subjects warning, agent filter.
    fireEvent.click(screen.getByRole("tab", { name: "Agent eval gate" }));
    expect(await screen.findByText(/Partial run \(4\/10 questions evaluated/)).toBeInTheDocument();
    expect(screen.getByText(/span multiple agents/)).toBeInTheDocument();
    expect(screen.getByText("Partial")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "support" } });
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith(expect.stringContaining("subject=support"))
    );

    // Retrieval tab: k > limit warning and metrics truncation note.
    fireEvent.click(screen.getByRole("tab", { name: "Retrieval" }));
    expect(await screen.findByText(/k \(10\) exceeds retrieval limit \(5\)/)).toBeInTheDocument();
    expect(screen.getByText(/Additional metrics omitted/)).toBeInTheDocument();
  });

  it("handles missing experiments and missing evaluation report artifacts gracefully", async () => {
    apiRequest.mockImplementation((path: string) => {
      if (path === "/platform/drift/overview") return Promise.resolve(overview);
      if (path.startsWith("/platform/drift/organizations/org_BBB222/runs?")) {
        return Promise.resolve({ ...runList, experiment_state: "missing", runs: [], mixed_datasets: false, mixed_models: false, truncated: false });
      }
      return Promise.reject(new ApiError("missing", 404));
    });

    render(<PlatformDriftPage />);
    await screen.findByText("<script>alert(1)</script> Beta Corp");
    fireEvent.click(screen.getByRole("button", { name: "Inspect evaluations" }));
    expect(await screen.findByText(/No MLflow prompt-drift experiment exists yet/)).toBeInTheDocument();

    cleanup();
    apiRequest.mockImplementation((path: string) => {
      if (path === "/platform/drift/overview") return Promise.resolve(overview);
      if (path.startsWith("/platform/drift/organizations/org_BBB222/runs?")) {
        return Promise.resolve({ ...runList, mixed_datasets: false, mixed_models: false, truncated: false });
      }
      if (path === "/platform/drift/organizations/org_BBB222/runs/run-2") {
        return Promise.reject(new ApiError("This drift run has no evaluation report artifact.", 404));
      }
      return Promise.reject(new Error(`Unexpected: ${path}`));
    });
    render(<PlatformDriftPage />);
    await screen.findByText("<script>alert(1)</script> Beta Corp");
    fireEvent.click(screen.getByRole("button", { name: "Inspect evaluations" }));
    fireEvent.click(await screen.findByRole("button", { name: "Inspect scores" }));
    expect(await screen.findByText("This drift run has no evaluation report artifact.")).toBeInTheDocument();
  });

  it("shows CI gate latest suites, filters, trend selector, and empty state", async () => {
    apiRequest.mockImplementation((path: string) => {
      if (path === "/platform/drift/overview") return Promise.resolve(overview);
      if (path.startsWith("/platform/drift/ci-gate?")) return Promise.resolve(ciGateResponse);
      return Promise.reject(new Error(`Unexpected: ${path}`));
    });

    render(<PlatformDriftPage />);
    await screen.findByText("<script>alert(1)</script> Beta Corp");
    fireEvent.click(screen.getByRole("tab", { name: "CI gate" }));

    expect(await screen.findByText("Latest: pass")).toBeInTheDocument();
    expect(screen.getAllByText("faithfulness").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("tool_correctness").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("2 / 2 passed")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Trend suite"), { target: { value: "faithfulness" } });
    expect(await screen.findByText(/CI faithfulness trend/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Branch"), { target: { value: "main" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith(expect.stringContaining("branch=main"))
    );

    cleanup();
    apiRequest.mockImplementation((path: string) => {
      if (path === "/platform/drift/overview") return Promise.resolve(overview);
      if (path.startsWith("/platform/drift/ci-gate?")) {
        return Promise.resolve({ latest: null, runs: [], suite_names: [], truncated: false });
      }
      return Promise.reject(new Error(`Unexpected: ${path}`));
    });
    render(<PlatformDriftPage />);
    await screen.findByText("<script>alert(1)</script> Beta Corp");
    fireEvent.click(screen.getByRole("tab", { name: "CI gate" }));
    expect(await screen.findByText(/No CI quality gate runs recorded yet/)).toBeInTheDocument();
  });
});
