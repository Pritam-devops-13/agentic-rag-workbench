/** Uploading several files at once: what to send, what each one came to, and when to stop.
 *
 *  The server takes one file per request on purpose: each file is its own job (own progress, own retry, own idempotency key), is
 *  admitted or refused on its own (a 409 for a duplicate must not sink its neighbours), and one oversized file cannot hold a whole
 *  batch in a single request. So several files are several requests, sent one after another, and every file ends with its own
 *  result, which the person sees file by file. This module is the part with no screen in it. */

import { ApiError } from "@/lib/api";
import type { DocumentRecord, Job } from "@/lib/types";

/** The most files taken in one go. Each is a request (and, queued, a job); this keeps one drop from flooding the queue or the
 *  person's rate limit, and keeps the result list readable. Choosing more is refused whole, not cut short. */
export const MAX_FILES_PER_BATCH = 20;

export const SUPPORTED_FILE = /\.(pdf|docx|xlsx|pptx)$/i;
export const UNSUPPORTED_FILE = "Choose a PDF, Word, Excel or PowerPoint file.";
export const tooManyFiles = (count: number): string => `You chose ${count} files. Choose up to ${MAX_FILES_PER_BATCH} at a time.`;

/** How one file ended:
 *  - queued / indexed: it is on its way into search (queued) or already in it (indexed);
 *  - unchanged: the server compared its hash and these exact bytes were already the current version: nothing was processed;
 *  - failed: the server refused it, or the request failed (the server's own words are kept);
 *  - skipped: it was never sent (a type that cannot be indexed, or an earlier refusal that every other file would meet too). */
export type UploadKind = "queued" | "indexed" | "unchanged" | "failed" | "skipped";

export type UploadOutcome = {
  name: string;
  kind: UploadKind;
  /** A whole sentence naming the file: what a single upload says in its notice. */
  notice: string;
  /** The same without the name, for a list that already shows it. */
  detail: string;
};

export type UploadResult = { outcome: UploadOutcome; job?: Job; document?: DocumentRecord };

export const toneOf = (kind: UploadKind): "success" | "error" | "info" => (kind === "queued" || kind === "indexed" ? "success" : kind === "failed" ? "error" : "info");

/** What the server's answer to one upload means. An async answer (Preference-Applied) carries a job to follow: 202 for a new job,
 *  200 with Idempotent-Replay when the same file is already being indexed. A synchronous answer carries the document. */
export function outcomeOfResponse(name: string, headers: Headers, payload: DocumentRecord | Job): UploadResult {
  if (headers.get("Preference-Applied") === "respond-async") {
    const replay = headers.get("Idempotent-Replay") === "true";
    return {
      job: payload as Job,
      outcome: replay
        ? { name, kind: "queued", notice: `${name} is already being indexed.`, detail: "Already being indexed." }
        : { name, kind: "queued", notice: `${name} was queued for indexing.`, detail: "Queued for indexing." }
    };
  }
  const document = payload as DocumentRecord;
  if (document.change === "unchanged") {
    // These exact bytes are already the current version: nothing was uploaded to storage, read or embedded again.
    const version = document.version ? ` (version ${document.version})` : "";
    return {
      outcome: {
        name,
        kind: "unchanged",
        notice: `${name} is already indexed${version} with exactly this content, so nothing was processed again.`,
        detail: `Already indexed${version} with exactly this content. Nothing was processed again.`
      }
    };
  }
  return { document, outcome: { name, kind: "indexed", notice: `${name} was indexed successfully.`, detail: "Indexed." } };
}

export function outcomeOfFailure(name: string, caught: unknown): UploadOutcome {
  // The server's own words: 403 (documents go into a workspace's collection), 404 (that collection is not there for you),
  // 409 (the same content is already indexed under another name), 413 (too large), 429 (too many uploads).
  const text = caught instanceof Error && caught.message ? caught.message : "The document could not be uploaded.";
  return { name, kind: "failed", notice: text, detail: text };
}

export const skipped = (name: string, reason: string): UploadOutcome => ({ name, kind: "skipped", notice: reason, detail: reason });

/** Does this failure mean every file after it would fail the same way? Then the rest are not sent. 403 and 404 are about the
 *  folder (not allowed, or gone), 429 is the person's upload allowance. A duplicate (409), an oversized file (413) or a file the
 *  server could not read (422) is about that file only, so the batch goes on. */
export function stopsBatch(caught: unknown): boolean {
  return caught instanceof ApiError && (caught.status === 403 || caught.status === 404 || caught.status === 429);
}

/** The files to send, and the ones that cannot be (by type), in the order they were chosen. */
export function sortFiles(files: File[]): { send: File[]; skip: UploadOutcome[] } {
  const send: File[] = [];
  const skip: UploadOutcome[] = [];
  for (const file of files) {
    if (SUPPORTED_FILE.test(file.name)) send.push(file);
    else skip.push(skipped(file.name, UNSUPPORTED_FILE));
  }
  return { send, skip };
}

export type BatchSummary = { tone: "success" | "error" | "info"; text: string };

/** One line for the whole batch: "3 uploaded · 1 already indexed · 1 failed". The tone is an error when anything needs attention. */
export function summarise(outcomes: UploadOutcome[]): BatchSummary {
  const count = (...kinds: UploadKind[]) => outcomes.filter((item) => kinds.includes(item.kind)).length;
  const sent = count("queued", "indexed");
  const parts = [
    sent ? `${sent} uploaded` : null,
    count("unchanged") ? `${count("unchanged")} already indexed` : null,
    count("failed") ? `${count("failed")} failed` : null,
    count("skipped") ? `${count("skipped")} not sent` : null
  ].filter((part): part is string => part !== null);
  const needsAttention = count("failed", "skipped") > 0;
  return {
    tone: needsAttention ? "error" : sent ? "success" : "info",
    text: `${outcomes.length} files: ${parts.join(" · ")}`
  };
}
