import type { AgentEvaluation, EvaluationMetrics } from "@/lib/types";

/** A finished evaluation for tests: v3 compared with v2, which was live. */
export const metrics = (over: Partial<EvaluationMetrics> = {}): EvaluationMetrics => ({ n: 5, scored: 5, failures: 0, mean_score: 0.9, pass_rate: 1, mean_tokens: 120, mean_steps: 3.5, ...over });
export const EVALUATION: AgentEvaluation = {
  baseline_version: 2, finished_at: "2026-11-02T10:00:00+00:00", planned: 5, candidate: metrics(), baseline: metrics({ mean_score: 0.7, failures: 1, pass_rate: 0.8 }),
  delta: 0.2, wins: 4, losses: 0, ties: 1, warnings: [], out_of_date: [], run_id: "run-1", experiment_id: "7", job_id: "job-1"
};
