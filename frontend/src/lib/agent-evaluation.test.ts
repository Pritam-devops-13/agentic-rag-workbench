import { describe, expect, it } from "vitest";

import { OVERRIDE_REASON_MAX, OVERRIDE_REASON_MIN, describeEvaluationJob, evaluationLine, jobVersion, metricRows, needsAttention, overrideReasonOf, parseQuestions, runUrl } from "@/lib/agent-evaluation";
import { EVALUATION, metrics } from "@/lib/agent-evaluation-fixture";
import type { Job } from "@/lib/types";

const job = (over: Partial<Job> = {}): Job => ({ job_id: "j1", type: "eval.agent", title: "Evaluate billing v3", state: "RUNNING", attempt: 1, max_attempts: 3, progress: {}, result: null, error: null, cancel_requested: false, created_at: "", started_at: null, finished_at: null, version: 1, ...over });

describe("parseQuestions", () => {
  it("takes one question per line, trimmed, without blanks or repeats", () => {
    expect(parseQuestions(" a \n\nb\na\n  \nc")).toEqual(["a", "b", "c"]);
    expect(parseQuestions("")).toEqual([]);
  });
});

describe("overrideReasonOf", () => {
  it("is the reason trimmed once it is long enough, and nothing before that", () => {
    expect(overrideReasonOf("  Needed for the launch.  ")).toBe("Needed for the launch.");
    expect(overrideReasonOf("x".repeat(OVERRIDE_REASON_MIN))).toBe("x".repeat(OVERRIDE_REASON_MIN));
    expect(overrideReasonOf("x".repeat(OVERRIDE_REASON_MIN - 1))).toBeNull();
  });

  it("counts the trimmed text, so spaces cannot make up the length", () => {
    expect(overrideReasonOf(`${" ".repeat(20)}short${" ".repeat(20)}`)).toBeNull();
    expect(overrideReasonOf(" ".repeat(50))).toBeNull();
  });

  it("is nothing when it is longer than the server takes", () => {
    expect(overrideReasonOf("x".repeat(OVERRIDE_REASON_MAX))).not.toBeNull();
    expect(overrideReasonOf("x".repeat(OVERRIDE_REASON_MAX + 1))).toBeNull();
  });
});

describe("evaluationLine", () => {
  it("gives the score and how it compares with the version it was measured against", () => {
    expect(evaluationLine(EVALUATION)).toBe("0.90 (+0.20 vs v2)");
    expect(evaluationLine({ ...EVALUATION, delta: -0.1 })).toBe("0.90 (-0.10 vs v2)");
  });

  it("is only the score when there was nothing to compare with, or nothing could be scored", () => {
    expect(evaluationLine({ ...EVALUATION, baseline_version: null, baseline: null, delta: null })).toBe("0.90");
    expect(evaluationLine({ ...EVALUATION, candidate: metrics({ mean_score: null }), delta: null })).toBe("no score");
  });
});

describe("needsAttention", () => {
  it("is true for a warning or for a score that no longer applies, and false otherwise", () => {
    expect(needsAttention(EVALUATION)).toBe(false);
    expect(needsAttention({ ...EVALUATION, warnings: ["lower"] })).toBe(true);
    expect(needsAttention({ ...EVALUATION, out_of_date: ["moved"] })).toBe(true);
  });
});

describe("metricRows", () => {
  it("sets the two versions side by side, and has no second column without a comparison", () => {
    const rows = metricRows(EVALUATION);
    expect(rows[0]).toEqual({ label: "Average score", candidate: "0.90", baseline: "0.70" });
    expect(rows.find((row) => row.label === "Failures")).toEqual({ label: "Failures", candidate: "0 of 5", baseline: "1 of 5" });
    expect(metricRows({ ...EVALUATION, baseline: null }).every((row) => row.baseline === null)).toBe(true);
  });
});

describe("runUrl", () => {
  it("links the MLflow run, and nothing when the run is not known", () => {
    expect(runUrl(EVALUATION)).toMatch(/\/#\/experiments\/7\/runs\/run-1$/);
    expect(runUrl({ ...EVALUATION, run_id: null })).toBeNull();
  });
});

describe("jobVersion", () => {
  it("reads the version from an evaluation job's title, for that agent only", () => {
    expect(jobVersion(job(), "billing")).toBe(3);
    expect(jobVersion(job(), "support")).toBeNull();
    expect(jobVersion(job({ title: "Judge run x" }), "billing")).toBeNull();
    expect(jobVersion(job({ title: null }), "billing")).toBeNull();
  });
});

describe("describeEvaluationJob", () => {
  it("says which question it is on, and what went wrong when it failed", () => {
    expect(describeEvaluationJob(job({ progress: { stage: "evaluating", done: 2, total: 5 } }))).toBe("Question 3 of 5");
    expect(describeEvaluationJob(job({ progress: { stage: "recording" } }))).toBe("Recording the result…");
    expect(describeEvaluationJob(job({ state: "FAILED", error: { message: "Agent 'x' has no version 9." } }))).toBe("Agent 'x' has no version 9.");
    expect(describeEvaluationJob(job({ state: "RETRY_WAIT" }))).toMatch(/not reachable/);
    expect(describeEvaluationJob(job({ state: "QUEUED" }))).toBe("Waiting for a worker");
  });
});
