"use client";

import { AlertTriangle, Check, LoaderCircle, X } from "lucide-react";

import { INGEST_STEPS, currentStep, describeJob, isActive, jobPercent } from "@/lib/jobs";
import type { Job } from "@/lib/types";

export function IngestionProgress({ jobs, onDismiss, onClearFinished, onCancel, onRetry, busyId }: { onCancel?: (job: Job) => void; onRetry?: (job: Job) => void; busyId?: string | null; jobs: Job[]; onDismiss: (jobId: string) => void; onClearFinished: () => void }) {
  if (!jobs.length) return null;
  const anyFinished = jobs.some((job) => !isActive(job));
  return <section className="ingest-card" aria-label="Document processing">
    <div className="section-heading"><div><h2>Processing</h2><p>{jobs.filter(isActive).length} in progress</p></div>{anyFinished && <button className="button button--ghost" onClick={onClearFinished}>Clear finished</button>}</div>
    <ul className="ingest-list">{jobs.map((job) => <JobRow key={job.job_id} job={job} onDismiss={onDismiss} onCancel={onCancel} onRetry={onRetry} busy={busyId === job.job_id} />)}</ul>
  </section>;
}

function JobRow({ job, onDismiss, onCancel, onRetry, busy }: { onCancel?: (job: Job) => void; onRetry?: (job: Job) => void; busy?: boolean; job: Job; onDismiss: (jobId: string) => void }) {
  const failed = job.state === "FAILED" || job.state === "CANCELLED";
  const active = isActive(job);
  const step = currentStep(job);
  const percent = jobPercent(job);
  return <li className={`ingest-row${failed ? " ingest-row--failed" : ""}`}>
    <div className="ingest-row__head">
      <strong title={job.title ?? undefined}>{job.title ?? "Document"}</strong>
      <span className="ingest-row__status" role="status">
        {active ? <LoaderCircle className="spin" size={14} aria-hidden="true" /> : failed ? <AlertTriangle size={14} aria-hidden="true" /> : <Check size={14} aria-hidden="true" />}
        {describeJob(job)}
      </span>
      {active && onCancel && <button className="button button--ghost" disabled={busy || job.cancel_requested} onClick={() => onCancel(job)}>{job.cancel_requested ? "Cancelling…" : "Cancel"}</button>}
      {job.state === "FAILED" && onRetry && <button className="button button--secondary" disabled={busy} onClick={() => onRetry(job)}>Retry</button>}
      {!active && <button className="icon-button" onClick={() => onDismiss(job.job_id)} aria-label={`Dismiss ${job.title ?? "document"}`}><X size={15} /></button>}
    </div>
    {!failed && <>
      <ol className="ingest-steps" aria-label="Steps">
        {INGEST_STEPS.map((item, index) => <li key={item.key} className={index < step ? "is-done" : index === step ? "is-current" : ""} aria-current={index === step ? "step" : undefined}>{item.label}</li>)}
      </ol>
      <div className="progress" role="progressbar" aria-label={`Progress for ${job.title ?? "document"}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span className={percent === undefined && active ? "progress__bar progress__bar--indeterminate" : "progress__bar"} style={percent === undefined ? undefined : { width: `${percent}%` }} />
      </div>
    </>}
  </li>;
}
