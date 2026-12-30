import { describe, expect, it } from "vitest";

import { currentStep, describeJob, isActive, jobPercent } from "./jobs";
import type { Job } from "./types";

const job = (over: Partial<Job> = {}): Job => ({
  job_id: "j1",
  type: "ingest.document",
  title: "handbook.pdf",
  state: "QUEUED",
  attempt: 1,
  max_attempts: 3,
  progress: {},
  result: null,
  error: null,
  cancel_requested: false,
  created_at: "2026-10-28T10:00:00Z",
  started_at: null,
  finished_at: null,
  version: 1,
  ...over
});

describe("job steps", () => {
  it("is on Queued until a worker has the job, then follows the reported stage", () => {
    expect(currentStep(job({ state: "PENDING" }))).toBe(0);
    expect(currentStep(job({ state: "QUEUED" }))).toBe(0);
    expect(currentStep(job({ state: "RUNNING", progress: { stage: "chunking" } }))).toBe(2);
    expect(currentStep(job({ state: "RUNNING", progress: { stage: "indexing" } }))).toBe(4);
  });

  it("treats a running job with an unknown stage as Reading, not as queued", () => {
    expect(currentStep(job({ state: "RUNNING", progress: { stage: "something-new" } }))).toBe(1);
    expect(currentStep(job({ state: "RUNNING" }))).toBe(1);
  });

  it("is past the last step once completed", () => {
    expect(currentStep(job({ state: "COMPLETED" }))).toBe(5);
  });
});

describe("job text", () => {
  it("shows counts when the worker reports them", () => {
    expect(describeJob(job({ state: "RUNNING", progress: { stage: "indexing", done: 40, total: 120 } }))).toBe(
      "Indexing 40 of 120"
    );
    expect(describeJob(job({ state: "RUNNING", progress: { stage: "extracting" } }))).toBe("Reading…");
  });

  it("explains the other states in plain words", () => {
    expect(describeJob(job({ state: "QUEUED" }))).toBe("Waiting for a worker");
    expect(describeJob(job({ state: "RETRY_WAIT" }))).toMatch(/trying again/);
    expect(describeJob(job({ state: "COMPLETED" }))).toBe("Indexed and searchable");
    expect(describeJob(job({ state: "FAILED", error: { message: "Unsupported file" } }))).toBe("Unsupported file");
    expect(describeJob(job({ state: "FAILED" }))).toBe("Indexing failed");
    expect(describeJob(job({ state: "CANCELLED" }))).toBe("Cancelled");
  });

  it("clamps the percentage and leaves it undefined when not reported", () => {
    expect(jobPercent(job({ state: "RUNNING", progress: { percent: 42 } }))).toBe(42);
    expect(jobPercent(job({ state: "RUNNING", progress: { percent: 140 } }))).toBe(100);
    expect(jobPercent(job({ state: "RUNNING" }))).toBeUndefined();
    expect(jobPercent(job({ state: "COMPLETED" }))).toBe(100);
  });

  it("counts PENDING, QUEUED, RUNNING and RETRY_WAIT as active", () => {
    for (const state of ["PENDING", "QUEUED", "RUNNING", "RETRY_WAIT"] as const) expect(isActive(job({ state }))).toBe(true);
    for (const state of ["COMPLETED", "FAILED", "CANCELLED"] as const) expect(isActive(job({ state }))).toBe(false);
  });
});
