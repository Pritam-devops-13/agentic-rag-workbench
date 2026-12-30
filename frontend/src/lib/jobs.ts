import type { Job, JobState } from "@/lib/types";

export const INGEST_JOB_TYPE = "ingest.document";

const ACTIVE_STATES: ReadonlySet<JobState> = new Set(["PENDING", "QUEUED", "RUNNING", "RETRY_WAIT"]);

export const isActive = (job: Job) => ACTIVE_STATES.has(job.state);

/** The steps an ingestion job moves through, in order. `stage` is what the worker reports while RUNNING. */
export const INGEST_STEPS = [
  { key: "queued", label: "Queued" },
  { key: "extracting", label: "Reading" },
  { key: "chunking", label: "Chunking" },
  { key: "storing", label: "Saving" },
  { key: "indexing", label: "Indexing" }
] as const;

/** Index of the step a job is on; the step count once it has completed. */
export function currentStep(job: Job): number {
  if (job.state === "COMPLETED") return INGEST_STEPS.length;
  if (job.state !== "RUNNING") return 0;
  const found = INGEST_STEPS.findIndex((step) => step.key === job.progress.stage);
  return found < 0 ? 1 : found;
}

/** One line for the user: what is happening now, with counts when the worker reports them. */
export function describeJob(job: Job): string {
  switch (job.state) {
    case "COMPLETED":
      return "Indexed and searchable";
    case "FAILED":
      return job.error?.message ?? "Indexing failed";
    case "CANCELLED":
      return "Cancelled";
    case "RETRY_WAIT":
      return "Hit a temporary problem, trying again";
    case "RUNNING": {
      const step = INGEST_STEPS[currentStep(job)];
      const { done, total } = job.progress;
      return typeof done === "number" && typeof total === "number" && total > 0
        ? `${step.label} ${done} of ${total}`
        : `${step.label}…`;
    }
    default:
      return "Waiting for a worker";
  }
}

/** 0-100 when the worker reports a percentage, otherwise undefined (show an indeterminate bar). */
export function jobPercent(job: Job): number | undefined {
  if (job.state === "COMPLETED") return 100;
  const percent = job.progress.percent;
  return typeof percent === "number" ? Math.max(0, Math.min(100, percent)) : undefined;
}
