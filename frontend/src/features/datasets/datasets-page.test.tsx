import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { EvalDatasetDetail, EvalDatasetOptions, EvalDatasetSummary, EvalPolicy } from "@/lib/types";

import DatasetsPage from "./datasets-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const summary: EvalDatasetSummary = {
  dataset_id: "ds-1",
  name: "org-qa",
  prompt_name: "qa",
  purpose: "prompt_evaluation",
  total_records: 2,
  reviewed_records: 1,
  pending_review: 1,
  tags: {}
};

const detail: EvalDatasetDetail = {
  dataset: summary,
  records: [
    {
      record_id: "rec-1",
      question: "What is our refund window?",
      expected_answer: "30 days",
      needs_review: true,
      variables: {},
      tags: {},
      production_response: "I think 14 days",
      judge_score: 0.2,
      judge_rationale: "Wrong policy window",
      source_id: "s1",
      trace_id: "t1"
    },
    {
      record_id: "rec-2",
      question: "How do I reset my password?",
      expected_answer: "Click Forgot password",
      needs_review: false,
      variables: {},
      tags: {},
      production_response: null,
      judge_score: null,
      judge_rationale: null,
      source_id: "s2",
      trace_id: null
    }
  ]
};

const policy: EvalPolicy = {
  prompt_name: "qa",
  dataset_id: "ds-1",
  dataset_name: "org-qa",
  gate_enabled: true,
  evaluation_schedule: "daily",
  model: null,
  last_eval_job_id: "job-9",
  last_eval_run_id: "run-9",
  last_eval_outcome: "pass",
  last_eval_mean_score: 0.88,
  last_eval_delta: 0.04,
  last_eval_at: "2026-12-20T06:00:00Z",
  next_run_at: "2026-12-21T06:00:00Z",
  updated_by: "admin@example.com",
  updated_at: "2026-12-20T06:00:00Z"
};

const options: EvalDatasetOptions = {
  schedules: ["off", "daily", "weekly"],
  models: ["gpt-test", "alt-model"],
  default_model: "gpt-test",
  max_import_bytes: 1048576,
  max_import_rows: 500,
  starter_versions: ["v3"],
  judge_configured: true
};

beforeEach(() => {
  apiRequest.mockReset();
  apiRequest.mockImplementation((path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (path === "/eval/datasets" && method === "GET") return Promise.resolve([summary]);
    if (path === "/eval/datasets/policies" && method === "GET") return Promise.resolve([policy]);
    if (path === "/eval/datasets/options" && method === "GET") return Promise.resolve(options);
    if (path === "/eval/datasets/onboarding" && method === "POST") {
      return Promise.resolve({ workspace: "org-aaa", review_queue_name: "production-regression-queue", review_queue_id: "ds-q" });
    }
    if (path === "/eval/datasets/org-qa" && method === "GET") return Promise.resolve(detail);
    if (path === "/eval/datasets/org-qa/import-starter" && method === "POST") {
      return Promise.resolve({ dataset: summary, imported_count: 5 });
    }
    if (path === "/eval/datasets/org-qa/records/rec-1" && method === "PUT") {
      return Promise.resolve({ ...detail.records[0], needs_review: false });
    }
    if (path === "/eval/datasets/org-qa/records/rec-2" && method === "DELETE") {
      return Promise.resolve(undefined);
    }
    if (path === "/eval/datasets/policies/qa" && method === "PUT") return Promise.resolve(policy);
    if (path === "/jobs" && method === "POST") return Promise.resolve({ job_id: "job-42" });
    return Promise.reject(new Error(`Unexpected call: ${method} ${path}`));
  });
});

afterEach(cleanup);

describe("DatasetsPage", () => {
  it("loads datasets, runs onboarding, opens a dataset, imports starter questions, approves and deletes cases", async () => {
    render(<DatasetsPage />);
    expect(await screen.findByText("org-qa")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Initialize review queue" }));
    expect(await screen.findByText(/Workspace ready \(org-aaa\)/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(await screen.findByText("What is our refund window?")).toBeInTheDocument();

    // Filter to Needs review.
    fireEvent.click(screen.getByRole("button", { name: "Needs review" }));
    expect(screen.getByText("What is our refund window?")).toBeInTheDocument();
    expect(screen.queryByText("How do I reset my password?")).toBeNull();

    // Starter import preserves warning about no platform answers copied.
    fireEvent.click(screen.getByRole("button", { name: "Import starter questions" }));
    expect(await screen.findByText(/without platform answers/)).toBeInTheDocument();

    // Approve pending case.
    fireEvent.click(screen.getByRole("button", { name: "Approve case rec-1" }));
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith(
        "/eval/datasets/org-qa/records/rec-1",
        expect.objectContaining({ method: "PUT" })
      )
    );

    // Inline confirmation for delete (no window.confirm).
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete case rec-2" }));
    const confirmGroup = screen.getByRole("group", { name: "Confirm delete case rec-2" });
    fireEvent.click(within(confirmGroup).getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith("/eval/datasets/org-qa/records/rec-2", { method: "DELETE" })
    );
  });

  it("saves an evaluation policy and triggers an eval.prompt background job", async () => {
    render(<DatasetsPage />);
    await screen.findByText("org-qa");

    fireEvent.click(screen.getByRole("tab", { name: /Policies & schedules/ }));
    expect(await screen.findByText("0.88", { exact: false })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Prompt name"), { target: { value: "qa" } });
    fireEvent.change(screen.getByLabelText("Dataset"), { target: { value: "org-qa" } });
    fireEvent.change(screen.getByLabelText("Schedule"), { target: { value: "weekly" } });
    fireEvent.click(screen.getByRole("button", { name: "Save policy" }));
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith(
        "/eval/datasets/policies/qa",
        expect.objectContaining({
          method: "PUT",
          body: JSON.stringify({ dataset_name: "org-qa", gate_enabled: true, evaluation_schedule: "weekly", model: null })
        })
      )
    );

    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(apiRequest).toHaveBeenCalledWith("/jobs", {
        method: "POST",
        body: JSON.stringify({
          type: "eval.prompt",
          params: { prompt_name: "qa", dataset_name: "org-qa", dataset_id: "ds-1" }
        })
      })
    );
    expect(await screen.findByText(/Queued evaluation job job-42/)).toBeInTheDocument();
  });
});
