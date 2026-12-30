import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import type { DocumentRecord, Job } from "@/lib/types";
import { MAX_FILES_PER_BATCH, outcomeOfFailure, outcomeOfResponse, skipped, sortFiles, stopsBatch, summarise, toneOf, tooManyFiles, UNSUPPORTED_FILE } from "@/lib/upload-batch";

const record = (over: Partial<DocumentRecord> = {}) => ({ document_id: "d1", filename: "a.pdf", change: "created", version: 1, ...over }) as DocumentRecord;
const job = { job_id: "j1", state: "QUEUED" } as unknown as Job;
const asyncHeaders = (replay = false) => new Headers({ "Preference-Applied": "respond-async", ...(replay ? { "Idempotent-Replay": "true" } : {}) });

describe("what one upload came to", () => {
  it("follows a queued job, and says whether it was new or already being indexed", () => {
    const fresh = outcomeOfResponse("a.pdf", asyncHeaders(), job);
    expect(fresh.job).toBe(job);
    expect(fresh.outcome).toMatchObject({ kind: "queued", notice: "a.pdf was queued for indexing.", detail: "Queued for indexing." });
    expect(outcomeOfResponse("a.pdf", asyncHeaders(true), job).outcome.notice).toBe("a.pdf is already being indexed.");
  });

  it("returns the document of an upload indexed on the spot", () => {
    const result = outcomeOfResponse("a.pdf", new Headers(), record());
    expect(result.document?.document_id).toBe("d1");
    expect(result.outcome).toMatchObject({ kind: "indexed", notice: "a.pdf was indexed successfully." });
  });

  it("calls exact bytes already indexed unchanged, names the version, and returns no document to list again", () => {
    const result = outcomeOfResponse("a.pdf", new Headers(), record({ change: "unchanged", version: 3 }));
    expect(result.document).toBeUndefined();
    expect(result.outcome.kind).toBe("unchanged");
    expect(result.outcome.notice).toBe("a.pdf is already indexed (version 3) with exactly this content, so nothing was processed again.");
    expect(outcomeOfResponse("a.pdf", new Headers(), record({ change: "unchanged", version: null })).outcome.notice).toBe("a.pdf is already indexed with exactly this content, so nothing was processed again.");
  });

  it("keeps the server's own words for a refusal, and has words of its own when there are none", () => {
    expect(outcomeOfFailure("a.pdf", new ApiError("Too large.", 413))).toMatchObject({ kind: "failed", notice: "Too large.", detail: "Too large." });
    expect(outcomeOfFailure("a.pdf", "weird").detail).toBe("The document could not be uploaded.");
    expect(outcomeOfFailure("a.pdf", new Error("")).detail).toBe("The document could not be uploaded.");
  });

  it("gives each kind a tone: sent is a success, failed an error, and the rest are only to be known", () => {
    expect(["queued", "indexed", "unchanged", "failed", "skipped"].map((kind) => toneOf(kind as never))).toEqual(["success", "success", "info", "error", "info"]);
  });
});

describe("when a batch stops", () => {
  it.each([403, 404, 429])("stops for %s, which every other file would meet too", (status) => expect(stopsBatch(new ApiError("no", status))).toBe(true));
  it.each([400, 409, 413, 422, 500])("goes on after %s, which is about that file", (status) => expect(stopsBatch(new ApiError("no", status))).toBe(false));
  it("goes on after a network failure that is not an API answer", () => expect(stopsBatch(new TypeError("Failed to fetch"))).toBe(false));
});

describe("choosing files", () => {
  it("sends the types that can be indexed in the order chosen, and sets the rest aside with the reason", () => {
    const files = ["a.PDF", "notes.txt", "b.docx", "c.xlsx", "d.pptx", "e.pdf.exe"].map((name) => new File(["x"], name));
    const { send, skip } = sortFiles(files);
    expect(send.map((file) => file.name)).toEqual(["a.PDF", "b.docx", "c.xlsx", "d.pptx"]);
    expect(skip.map((item) => [item.name, item.kind, item.detail])).toEqual([["notes.txt", "skipped", UNSUPPORTED_FILE], ["e.pdf.exe", "skipped", UNSUPPORTED_FILE]]);
  });

  it("names the limit in the refusal", () => {
    expect(MAX_FILES_PER_BATCH).toBe(20);
    expect(tooManyFiles(25)).toBe("You chose 25 files. Choose up to 20 at a time.");
  });

  it("explains a file that was not sent in its own words", () => expect(skipped("a.pdf", "Because.")).toEqual({ name: "a.pdf", kind: "skipped", notice: "Because.", detail: "Because." }));
});

describe("the one-line summary", () => {
  const of = (...kinds: Array<"queued" | "indexed" | "unchanged" | "failed" | "skipped">) => kinds.map((kind, index) => ({ name: `f${index}`, kind, notice: "", detail: "" }));

  it("counts what was uploaded, and only the groups that exist", () => {
    expect(summarise(of("queued", "indexed", "indexed"))).toEqual({ tone: "success", text: "3 files: 3 uploaded" });
  });

  it("is an error when anything failed or was not sent, even if the rest went well", () => {
    expect(summarise(of("indexed", "failed"))).toEqual({ tone: "error", text: "2 files: 1 uploaded · 1 failed" });
    expect(summarise(of("indexed", "skipped", "skipped")).tone).toBe("error");
  });

  it("is only information when nothing needed doing", () => {
    expect(summarise(of("unchanged", "unchanged"))).toEqual({ tone: "info", text: "2 files: 2 already indexed" });
  });

  it("is a success when some were new and the others already there", () => {
    expect(summarise(of("indexed", "unchanged")).tone).toBe("success");
  });
});
