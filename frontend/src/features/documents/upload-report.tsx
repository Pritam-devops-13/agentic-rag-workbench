import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";

import { summarise, toneOf, type UploadKind, type UploadOutcome } from "@/lib/upload-batch";

/** The word beside each file, so the result never depends on colour alone. */
const LABEL: Record<UploadKind, string> = {
  queued: "Queued",
  indexed: "Indexed",
  unchanged: "Already indexed",
  failed: "Failed",
  skipped: "Not sent"
};

/** What happened to each file of an upload of several, one row each, under a one-line summary. A single file is told in the
 *  page's ordinary notice instead; this is only for a batch, where "3 uploaded" alone would hide which one failed and why. */
export function UploadReport({ outcomes, onDismiss }: { outcomes: UploadOutcome[]; onDismiss: () => void }) {
  const summary = summarise(outcomes);
  const Icon = summary.tone === "success" ? CheckCircle2 : summary.tone === "info" ? Info : AlertCircle;
  return (
    <section className={`notice notice--${summary.tone} upload-report`} role={summary.tone === "error" ? "alert" : "status"} aria-label="Upload results">
      <div className="upload-report__head">
        <Icon size={18} aria-hidden="true" />
        <strong>{summary.text}</strong>
        <button className="icon-button" onClick={onDismiss} aria-label="Dismiss upload results"><X size={16} /></button>
      </div>
      <ul className="upload-report__list">
        {outcomes.map((item, index) => (
          <li key={`${index}-${item.name}`} className={`upload-report__row upload-report__row--${toneOf(item.kind)}`}>
            <strong title={item.name}>{item.name}</strong>
            <em>{LABEL[item.kind]}</em>
            <small>{item.detail}</small>
          </li>
        ))}
      </ul>
    </section>
  );
}
