import { consoleUrl } from "@/lib/consoles";
import { isActive } from "@/lib/jobs";
import type { AgentEvaluation, Job } from "@/lib/types";

export const JOB_TYPE = "eval.agent";
/** The most questions one evaluation takes; the server enforces the same number. */
export const MAX_QUESTIONS = 20;
/** How long the reason for making a version live past the evaluation gate may be; the server enforces the same numbers. */
export const OVERRIDE_REASON_MIN = 10;
export const OVERRIDE_REASON_MAX = 300;

/** The reason as it is sent (trimmed), or null while it is too short to be one. The server counts the trimmed text too. */
export function overrideReasonOf(text: string): string | null {
  const reason = text.trim();
  return reason.length >= OVERRIDE_REASON_MIN && reason.length <= OVERRIDE_REASON_MAX ? reason : null;
}

/** The questions in a text box: one per line, trimmed, without blanks or repeats. */
export function parseQuestions(text: string): string[] {
  const found: string[] = [];
  for (const line of text.split("\n")) {
    const question = line.trim();
    if (question && !found.includes(question)) found.push(question);
  }
  return found;
}

export const score = (value: number | null) => (value === null ? "no score" : value.toFixed(2));
const percent = (value: number | null) => (value === null ? "-" : `${Math.round(value * 100)}%`);

/** One line for a table cell: the score, and how it compares with the live version it was measured against. */
export function evaluationLine(evaluation: AgentEvaluation): string {
  const own = score(evaluation.candidate.mean_score);
  if (evaluation.delta === null || evaluation.baseline_version === null) return own;
  const sign = evaluation.delta > 0 ? "+" : evaluation.delta < 0 ? "-" : "±";
  return `${own} (${sign}${Math.abs(evaluation.delta).toFixed(2)} vs v${evaluation.baseline_version})`;
}

/** Whether to draw attention: it was measured poorly, or it was measured against something that has since moved. */
export const needsAttention = (evaluation: AgentEvaluation) => evaluation.warnings.length > 0 || evaluation.out_of_date.length > 0;

/** The figures of a card, side by side: the evaluated version and (when there was one) the version it was compared with. */
export function metricRows(evaluation: AgentEvaluation): Array<{ label: string; candidate: string; baseline: string | null }> {
  const { candidate, baseline } = evaluation;
  const both = (pick: (m: NonNullable<AgentEvaluation["baseline"]>) => string) => ({ candidate: pick(candidate), baseline: baseline ? pick(baseline) : null });
  return [
    { label: "Average score", ...both((m) => score(m.mean_score)) },
    { label: "Passed", ...both((m) => percent(m.pass_rate)) },
    { label: "Failures", ...both((m) => `${m.failures} of ${m.n}`) },
    { label: "Tokens per question", ...both((m) => String(m.mean_tokens)) },
    { label: "Steps per question", ...both((m) => String(m.mean_steps)) }
  ];
}

/** Where the full per-question detail is: the MLflow run of this evaluation. */
export function runUrl(evaluation: AgentEvaluation): string | null {
  if (!evaluation.run_id || !evaluation.experiment_id) return null;
  return `${consoleUrl("mlflow")}/#/experiments/${encodeURIComponent(evaluation.experiment_id)}/runs/${encodeURIComponent(evaluation.run_id)}`;
}

/** The version an evaluation job is about, from its title ("Evaluate billing v3"), or null for any other job. */
export function jobVersion(job: Job, agent: string): number | null {
  const match = /^Evaluate (.+) v(\d+)$/.exec(job.title ?? "");
  return match && match[1] === agent ? Number(match[2]) : null;
}

/** What the person should be told while the job runs or after it failed. */
export function describeEvaluationJob(job: Job): string {
  switch (job.state) {
    case "COMPLETED":
      return "Done";
    case "FAILED":
      return job.error?.message ?? "The evaluation failed.";
    case "CANCELLED":
      return "The evaluation was cancelled.";
    case "RETRY_WAIT":
      return "The model was not reachable; trying again.";
    case "RUNNING": {
      const { stage, done, total } = job.progress;
      if (stage === "evaluating" && typeof done === "number" && typeof total === "number") return `Question ${Math.min(done + 1, total)} of ${total}`;
      return stage === "recording" ? "Recording the result…" : "Getting ready…";
    }
    default:
      return "Waiting for a worker";
  }
}

export { isActive };
