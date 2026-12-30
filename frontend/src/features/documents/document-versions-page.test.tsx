import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { DocumentEvent, DocumentRecord, DocumentVersion, VersionDiff } from "@/lib/types";

import DocumentVersionsPage from "./document-versions-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const version = (over: Partial<DocumentVersion>): DocumentVersion => ({
  document_id: "d1",
  version: 1,
  state: "superseded",
  filename: "Fee Structure.pdf",
  content_sha256: "a".repeat(64),
  size_bytes: 2048,
  page_count: 4,
  file_type: "pdf",
  chunk_count: 10,
  chunks_reused: 6,
  chunks_embedded: 4,
  original_stored: true,
  rolled_back_from: null,
  uploaded_by: "user_1",
  uploaded_by_role: "member",
  created_at: "2026-10-01T10:00:00Z",
  published_at: null,
  published_by: null,
  published_by_role: null,
  ...over
});

const VERSIONS = [
  version({ version: 1, state: "superseded" }),
  version({ version: 2, state: "published", original_stored: false }),
  version({ version: 3, state: "draft" })
];

const record = (can: DocumentRecord["can"]): DocumentRecord => ({
  document_id: "d1",
  filename: "Fee Structure.pdf",
  size_bytes: 2048,
  chunk_count: 10,
  latest_version: 3,
  published_version: 2,
  page_count: 4,
  file_type: "pdf",
  updated_at: null,
  created_at: "2026-10-01T10:00:00Z",
  can
});

const EVENTS: DocumentEvent[] = [
  { seq: 1, version: 1, event: "uploaded", actor_id: "u", actor_role: "member", filename: "f", created_at: "2026-10-01T10:00:00Z" },
  { seq: 2, version: 3, event: "rolled_back", actor_id: "u", actor_role: "admin", filename: "f", created_at: "2026-10-02T10:00:00Z" }
];

function serve(can: DocumentRecord["can"], extra: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = extra(path, init);
    if (custom !== undefined) return custom;
    if (path === "/rag/documents") return [record(can)];
    if (path === "/rag/documents/d1/versions") return VERSIONS;
    if (path === "/rag/documents/d1/events") return EVENTS;
    return undefined;
  });
}

const ADMIN = { update: true, publish: true, delete: true };
const OWNER = { update: true, publish: false, delete: true };
const OTHER = { update: false, publish: false, delete: false };

const rowFor = (label: string) => screen.getByRole("row", { name: new RegExp(`^${label}(?!\\d)`) });

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("DocumentVersionsPage", () => {
  it("lists versions newest first with their state", async () => {
    serve(ADMIN);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    const order = screen.getAllByRole("rowheader").map((cell) => cell.textContent);
    expect(order[0]).toContain("v3");
    expect(order[2]).toContain("v1");
    expect(within(rowFor("v3")).getByText("Draft")).toBeInTheDocument();
    expect(within(rowFor("v2")).getByText("Published")).toBeInTheDocument();
  });

  it("offers publish, roll back and discard to an administrator, each on the right state", async () => {
    serve(ADMIN);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    expect(within(rowFor("v3")).getByRole("button", { name: "Publish" })).toBeInTheDocument();
    expect(within(rowFor("v3")).getByRole("button", { name: "Discard" })).toBeInTheDocument();
    expect(within(rowFor("v3")).queryByRole("button", { name: /Roll back/ })).toBeNull();
    expect(within(rowFor("v1")).getByRole("button", { name: /Roll back/ })).toBeInTheDocument();
    expect(within(rowFor("v2")).queryByRole("button")).toBeNull();
  });

  it("lets an owner discard a draft but not publish or roll back", async () => {
    serve(OWNER);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    expect(within(rowFor("v3")).getByRole("button", { name: "Discard" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Roll back/ })).toBeNull();
    expect(screen.getByText(/once an administrator publishes it/)).toBeInTheDocument();
  });

  it("shows no change buttons when the server says the caller may change nothing", async () => {
    serve(OTHER);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    for (const name of ["Publish", "Discard", /Roll back/]) expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("asks before publishing, then publishes and reloads", async () => {
    const calls: Array<[string, string | undefined]> = [];
    serve(ADMIN, (path, init) => {
      if (init?.method) {
        calls.push([path, init.method]);
        return record(ADMIN);
      }
    });
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    fireEvent.click(within(rowFor("v3")).getByRole("button", { name: "Publish" }));
    expect(screen.getByText(/Publish version 3\?/)).toBeInTheDocument();
    expect(calls).toEqual([]); // nothing is sent until it is confirmed
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Publish" }));
    await waitFor(() => expect(calls).toEqual([["/rag/documents/d1/versions/3/publish", "POST"]]));
    expect(await screen.findByText("Version 3 is published.")).toBeInTheDocument();
  });

  it("can cancel a confirmation without sending anything", async () => {
    const sent: string[] = [];
    serve(ADMIN, (path, init) => {
      if (init?.method) sent.push(path);
    });
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    fireEvent.click(within(rowFor("v3")).getByRole("button", { name: "Discard" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(/Discard draft version 3\?/)).toBeNull();
    expect(sent).toEqual([]);
  });

  it("links the original only for versions whose original was kept", async () => {
    serve(ADMIN);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    const link = within(rowFor("v1")).getByRole("link", { name: /Download the original of version 1/ });
    expect(link).toHaveAttribute("href", "/backend/rag/documents/d1/versions/1/file");
    expect(within(rowFor("v2")).queryByRole("link")).toBeNull();
  });

  it("says outright when a version's original was not kept, instead of leaving a gap", async () => {
    serve(ADMIN);
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    expect(within(rowFor("v2")).getByText("Original not kept")).toBeInTheDocument();
    expect(within(rowFor("v1")).queryByText("Original not kept")).toBeNull();
  });

  it("lists every version of the file, newest content told apart by its fingerprint", async () => {
    const changed = [
      version({ version: 1, state: "superseded", content_sha256: "1111111122222222" + "0".repeat(48) }),
      version({ version: 2, state: "published", content_sha256: "aaaaaaaabbbbbbbb" + "0".repeat(48) })
    ];
    serve(ADMIN, (path) => (path === "/rag/documents/d1/versions" ? changed : undefined));
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v2");
    // The first eight characters of each file's SHA-256, with the whole hash on hover: same name, different content.
    expect(within(rowFor("v1")).getByText("11111111")).toHaveAttribute("title", `SHA-256 ${"1111111122222222" + "0".repeat(48)}`);
    expect(within(rowFor("v2")).getByText("aaaaaaaa")).toBeInTheDocument();
    expect(within(rowFor("v1")).getByRole("link", { name: /Download the original of version 1/ })).toBeInTheDocument();
    expect(within(rowFor("v2")).getByRole("link", { name: /Download the original of version 2/ })).toBeInTheDocument();
  });

  it("tells a re-split from the file before it: same content, a different cut", async () => {
    const resplit = [
      version({ version: 1, state: "superseded", chunk_size: 1200, chunk_overlap: 150 }),
      version({ version: 2, state: "published", chunk_size: 600, chunk_overlap: 90, chunk_count: 21 })
    ];
    serve(ADMIN, (path) => (path === "/rag/documents/d1/versions" ? resplit : undefined));
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v2");
    // Both rows carry the same fingerprint (the bytes did not change); what differs is how they were cut.
    expect(within(rowFor("v1")).getByText("aaaaaaaa")).toBeInTheDocument();
    expect(within(rowFor("v2")).getByText("aaaaaaaa")).toBeInTheDocument();
    expect(within(rowFor("v1")).getByText("Split in 1,200-character passages, 150 overlap")).toBeInTheDocument();
    expect(within(rowFor("v2")).getByText("Split in 600-character passages, 90 overlap")).toBeInTheDocument();
  });

  it("says so when a version was written before the splitting was recorded", async () => {
    serve(ADMIN, (path) => (path === "/rag/documents/d1/versions" ? [version({ version: 1, state: "published" })] : undefined));
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v1");
    expect(within(rowFor("v1")).getByText("Splitting not recorded")).toBeInTheDocument();
  });

  it("compares two versions and reports removed, added and unchanged passages", async () => {
    const diff: VersionDiff = {
      document_id: "d1",
      from_version: 2,
      to_version: 3,
      removed: [{ chunk_sha256: "r1", chunk_index: 0, page_number: 2, text: "Refund within 15 days." }],
      added: [{ chunk_sha256: "a1", chunk_index: 0, page_number: 2, text: "Refund within 30 days." }],
      unchanged: 8
    };
    serve(ADMIN, (path) => (path.includes("/diff/") ? diff : undefined));
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v3");
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    expect(await screen.findByText(/1 removed, 1 added, 8 unchanged/)).toBeInTheDocument();
    expect(screen.getByText("Refund within 15 days.")).toBeInTheDocument();
    expect(screen.getByText("Refund within 30 days.")).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/rag/documents/d1/versions/2/diff/3");
  });

  it("does not offer a comparison for a document with one version", async () => {
    apiRequest.mockImplementation(async (path: string) =>
      path === "/rag/documents" ? [record(ADMIN)] : path.endsWith("/events") ? [] : [VERSIONS[0]]
    );
    render(<DocumentVersionsPage documentId="d1" />);
    await screen.findByText("v1");
    expect(screen.queryByRole("button", { name: "Compare" })).toBeNull();
  });

  it("shows the change ledger in plain words", async () => {
    serve(ADMIN);
    render(<DocumentVersionsPage documentId="d1" />);
    expect(await screen.findByText(/Rolled back · version 3/)).toBeInTheDocument();
    expect(screen.getByText(/Uploaded · version 1/)).toBeInTheDocument();
  });

  it("says so when the document is not found or not visible", async () => {
    apiRequest.mockRejectedValue(new ApiError("Not found.", 404));
    render(<DocumentVersionsPage documentId="d1" />);
    expect(await screen.findByText(/not found, or you do not have access/)).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
