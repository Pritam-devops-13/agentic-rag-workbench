import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import type { DocumentRecord } from "@/lib/types";

import DocumentsPage from "./documents-page";

const apiRequest = vi.fn();
const authenticatedFetch = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args)
}));
vi.mock("@/hooks/use-jobs", () => ({ useJobs: () => ({ jobs: [], track: vi.fn(), dismiss: vi.fn(), clearFinished: vi.fn() }) }));

const doc = (over: Partial<DocumentRecord>): DocumentRecord => ({
  document_id: "d1", filename: "handbook.pdf", size_bytes: 2048, chunk_count: 10, latest_version: 1, published_version: 1,
  page_count: 2, file_type: "pdf", updated_at: null, created_at: "2026-10-24T00:00:00Z", ...over
});

const space = (id: string, name: string, edit = true): Workspace => ({ id, name, description: "", collection_count: 0, can: { edit, manage: edit } });
const coll = (id: string, name: string, project_id: string | null, over: Partial<Collection> = {}): Collection => ({ id, name, project_id, document_count: 0, can: { write: true, manage: true }, ...over });

let documents: DocumentRecord[];
let collections: Collection[];
let workspaces: Workspace[];
/** The API as the documents screen sees it; a test changes what it answers, or what a path does, through `custom`. */
let custom: (path: string, init?: RequestInit) => unknown;
const posts = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "POST");

beforeEach(() => {
  apiRequest.mockReset();
  authenticatedFetch.mockReset();
  documents = [doc({}), doc({ document_id: "d2", filename: "contract.docx", chunk_count: 5, size_bytes: 1024 })];
  collections = [coll("c1", "Contracts", "p1")];
  workspaces = [space("p1", "Finance")];
  custom = () => undefined;
  window.localStorage.clear(); // the model picker remembers its choice in the browser
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const answer = custom(path, init);
    if (answer instanceof Error) throw answer;
    if (answer !== undefined) return answer;
    if (path === "/rag/documents") return documents;
    if (path === "/rag/collections" && !init?.method) return collections;
    if (path === "/projects") return workspaces;
    return undefined;
  });
});
afterEach(cleanup);

const choose = async (name: string) => {
  const select = await screen.findByLabelText("Upload into");
  await waitFor(() => expect(within(select).getAllByRole("option").length).toBeGreaterThan(1));
  fireEvent.change(select, { target: { value: within(select).getByRole("option", { name }).getAttribute("value") } });
};
const dropFile = (name = "new.pdf") => fireEvent.drop(screen.getByTestId("upload-card"), { dataTransfer: { files: [new File(["x"], name, { type: "application/pdf" })] } });
const bodyOfUpload = () => (authenticatedFetch.mock.calls[0][1] as { body: FormData }).body;

describe("DocumentsPage", () => {
  it("totals the library in the compact summary", async () => {
    render(<DocumentsPage />);
    const stats = await screen.findByLabelText("Library totals");
    await waitFor(() => expect(stats.textContent).toContain("15"));
    expect(stats.textContent).toContain("3 KB");
    expect(stats.textContent).toMatch(/2 documents/);
  });

  it("filters the file list by name, case-insensitively, and says when nothing matches", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    fireEvent.change(screen.getByLabelText("Filter files"), { target: { value: "CONTRACT" } });
    expect(screen.queryByText("handbook.pdf")).toBeNull();
    expect(screen.getByText("contract.docx")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Filter files"), { target: { value: "zzz" } });
    expect(screen.getByText(/No file matches/)).toBeTruthy();
  });

  it("uploads a file dropped on the drop zone", async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf" }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledWith("/rag/documents", expect.objectContaining({ method: "POST" })));
    await screen.findByText("new.pdf");
  });
});

describe("DocumentsPage uploading a file that is already indexed", () => {
  it("says so, and does not list it again or call it a success, when these exact bytes are the current version", async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d1", filename: "handbook.pdf", change: "unchanged", version: 3 }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile("handbook.pdf");
    const notice = (await screen.findByText(/is already indexed/)).closest(".notice");
    expect(notice).toHaveTextContent("handbook.pdf is already indexed (version 3) with exactly this content, so nothing was processed again.");
    expect(notice).toHaveClass("notice--info");
    expect(screen.queryByText(/was indexed successfully/)).toBeNull();
    expect(screen.getAllByText("handbook.pdf")).toHaveLength(1); // not added a second time
  });

  it("does not claim a version when the server named none", async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ filename: "handbook.pdf", change: "unchanged" }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile("handbook.pdf");
    expect(await screen.findByText(/is already indexed with exactly this content/)).toBeInTheDocument();
  });

  it("shows the server's words, as an error, when the same content is already indexed under another name", async () => {
    const message = "This file's content is already indexed as \u201chandbook.pdf\u201d in the same collection, so it was not processed again.";
    authenticatedFetch.mockRejectedValue(new ApiError(message, 409));
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile("copy-of-handbook.pdf");
    expect((await screen.findByText(message)).closest(".notice")).toHaveClass("notice--error");
    expect(screen.queryByText("copy-of-handbook.pdf")).toBeNull();
  });

  it("still says a new file was indexed", async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf", change: "created", version: 1 }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile();
    expect(await screen.findByText("new.pdf was indexed successfully.")).toBeInTheDocument();
  });
});

describe("DocumentsPage drop zone", () => {
  it("is available before the first document exists", async () => {
    documents = [];
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d9", filename: "first.pdf" }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("No documents yet");
    await choose("Contracts");
    dropFile("first.pdf");
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
  });

  it("takes several files at once, and offers the file picker for several", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    expect(screen.getByLabelText("Choose documents")).toHaveAttribute("multiple");
  });
});

describe("DocumentsPage uploading several files", () => {
  const dropFiles = (...names: string[]) => fireEvent.drop(screen.getByTestId("upload-card"), { dataTransfer: { files: names.map((name) => new File(["x"], name)) } });
  const sent = () => authenticatedFetch.mock.calls.map(([, init]) => ((init as { body: FormData }).body.get("file") as File).name);
  /** Every upload answers as the server would for a document indexed on the spot, unless the test says otherwise for that file. */
  const answerWith = (byName: Record<string, () => Promise<unknown>> = {}) => authenticatedFetch.mockImplementation(async (_path: string, init: { body: FormData }) => {
    const name = (init.body.get("file") as File).name;
    if (byName[name]) return byName[name]();
    return { json: async () => doc({ document_id: `id-${name}`, filename: name, change: "created", version: 1 }), headers: new Headers() };
  });
  const report = async () => within(await screen.findByLabelText("Upload results"));

  it("sends each file in its own request, one after another, into the chosen folder, and lists each result", async () => {
    answerWith();
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "b.docx", "c.xlsx");
    const results = await report();
    expect(sent()).toEqual(["a.pdf", "b.docx", "c.xlsx"]);
    for (const [, init] of authenticatedFetch.mock.calls) expect((init as { body: FormData }).body.get("collection_id")).toBe("c1");
    expect(results.getByText("3 files: 3 uploaded")).toBeInTheDocument();
    expect(results.getAllByText("Indexed")).toHaveLength(3);
    // All three are in the file list now, newest first.
    expect(screen.getByText("a.pdf")).toBeInTheDocument();
    expect(screen.getByText("c.xlsx")).toBeInTheDocument();
  });

  it("does not start a file before the one before it has finished", async () => {
    let release: () => void = () => undefined;
    const first = new Promise<void>((resolve) => { release = resolve; });
    answerWith({ "a.pdf": async () => { await first; return { json: async () => doc({ document_id: "ida", filename: "a.pdf" }), headers: new Headers() }; } });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "b.pdf");
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "Uploading 1 of 2…" })).toBeDisabled();
    expect(authenticatedFetch).toHaveBeenCalledTimes(1);
    release();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(2));
    await report();
  });

  it("keeps going when one file is refused, and says which one and why in the server's words", async () => {
    const message = "This file's content is already indexed as \u201chandbook.pdf\u201d in the same collection, so it was not processed again.";
    answerWith({ "copy.pdf": async () => { throw new ApiError(message, 409); } });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "copy.pdf", "z.pdf");
    const results = await report();
    expect(sent()).toEqual(["a.pdf", "copy.pdf", "z.pdf"]); // the refusal of one did not stop the others
    expect(results.getByText("3 files: 2 uploaded · 1 failed")).toBeInTheDocument();
    const row = results.getByText("copy.pdf").closest("li")!;
    expect(row).toHaveTextContent("Failed");
    expect(row).toHaveTextContent(message);
    expect(screen.getByLabelText("Upload results")).toHaveClass("notice--error");
  });

  it("counts a file whose exact content is already indexed as already indexed, and does not list it a second time", async () => {
    answerWith({ "handbook.pdf": async () => ({ json: async () => doc({ document_id: "d1", filename: "handbook.pdf", change: "unchanged", version: 3 }), headers: new Headers() }) });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("handbook.pdf", "new.pdf");
    const results = await report();
    expect(results.getByText("2 files: 1 uploaded · 1 already indexed")).toBeInTheDocument();
    expect(results.getByText("handbook.pdf").closest("li")).toHaveTextContent("Already indexed (version 3) with exactly this content. Nothing was processed again.");
    expect(screen.getByLabelText("Upload results")).toHaveClass("notice--success");
    expect(screen.getAllByText("handbook.pdf")).toHaveLength(2); // once in the file list, once in the results: not added to the list again
  });

  it("does not send a file type that cannot be indexed, and lists it as not sent", async () => {
    answerWith();
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "notes.txt");
    const results = await report();
    expect(sent()).toEqual(["a.pdf"]);
    const row = results.getByText("notes.txt").closest("li")!;
    expect(row).toHaveTextContent("Not sent");
    expect(row).toHaveTextContent("Choose a PDF, Word, Excel or PowerPoint file.");
    expect(results.getByText("2 files: 1 uploaded · 1 not sent")).toBeInTheDocument();
  });

  it("stops at a refusal every file would meet, and says the rest were not sent", async () => {
    answerWith({ "b.pdf": async () => { throw new ApiError("Too many uploads. Try again in a minute.", 429); } });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "b.pdf", "c.pdf", "d.pdf");
    const results = await report();
    expect(sent()).toEqual(["a.pdf", "b.pdf"]); // c and d were never tried
    expect(results.getByText("4 files: 1 uploaded · 1 failed · 2 not sent")).toBeInTheDocument();
    expect(results.getByText("c.pdf").closest("li")).toHaveTextContent("Not sent, because an earlier file was refused: Too many uploads. Try again in a minute.");
  });

  it("refuses more files than the limit as a whole, instead of sending some", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles(...Array.from({ length: 21 }, (_, index) => `f${index}.pdf`));
    expect(await screen.findByText("You chose 21 files. Choose up to 20 at a time.")).toBeInTheDocument();
    expect(authenticatedFetch).not.toHaveBeenCalled();
  });

  it("asks for a folder first for several files too, and sends nothing", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    dropFiles("a.pdf", "b.pdf");
    expect(await screen.findByText("Choose a folder to upload into first.")).toBeInTheDocument();
    expect(authenticatedFetch).not.toHaveBeenCalled();
  });

  it("follows each queued file as its own job", async () => {
    authenticatedFetch.mockImplementation(async (_path: string, init: { body: FormData }) => {
      const name = (init.body.get("file") as File).name;
      return { json: async () => ({ job_id: `job-${name}`, state: "QUEUED" }), headers: new Headers({ "Preference-Applied": "respond-async" }) };
    });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "b.pdf");
    const results = await report();
    expect(results.getByText("2 files: 2 uploaded")).toBeInTheDocument();
    expect(results.getAllByText("Queued")).toHaveLength(2);
  });

  it("tells a single file in the ordinary notice, not in a list", async () => {
    answerWith();
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("only.pdf");
    expect(await screen.findByText("only.pdf was indexed successfully.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Upload results")).toBeNull();
  });

  it("can dismiss the results", async () => {
    answerWith();
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFiles("a.pdf", "b.pdf");
    await report();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss upload results" }));
    expect(screen.queryByLabelText("Upload results")).toBeNull();
  });
});

describe("Document questions", () => {
  it("submits the question and renders the returned answer and citation", async () => {
    custom = (path) => (path === "/rag/query" ? { answer: "The window is thirty days.", citations: [{ chunk_id: "chunk1", filename: "handbook.pdf", page_number: 2, version: 3, document_id: "doc 1", excerpt: "Returns within thirty days." }] } : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "What is the return window?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
    await screen.findByText("The window is thirty days.");
    expect(apiRequest).toHaveBeenCalledWith("/rag/query", { method: "POST", body: JSON.stringify({ question: "What is the return window?", save_history: true }) });
    expect(screen.getByText(/Page 2/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open handbook.pdf (v3)" })).toHaveAttribute("href", "/app/documents/doc%201");
  });
  it("shows a citation without a link when the passage has no document id", async () => {
    custom = (path) => (path === "/rag/query" ? { answer: "Yes.", citations: [{ chunk_id: "c", filename: "old.pdf", page_number: null, location: "document", excerpt: "Text." }] } : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Q" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
    await screen.findByText("Yes.");
    expect(screen.queryByRole("link", { name: /Open old\.pdf/ })).toBeNull();
  });
  const passage = (name: string, page: number, cited?: boolean) => ({
    chunk_id: `chunk-${name}`, filename: name, page_number: page, location: "document", excerpt: `Text of ${name}.`, version: 1, document_id: `doc-${name}`,
    ...(cited === undefined ? {} : { cited })
  });
  const askWith = async (answer: string, citations: unknown[]) => {
    custom = (path) => (path === "/rag/query" ? { answer, citations } : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Q" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
    await screen.findByText(answer);
  };
  it("lists only the passages the answer cites as its sources, and keeps the rest apart under their own label", async () => {
    await askWith("Leave is ten days.", [passage("a.pdf", 1, true), passage("b.pdf", 2, false), passage("c.pdf", 3, true), passage("d.pdf", 4, false)]);
    expect(screen.getByText("Sources")).toBeInTheDocument();
    const more = screen.getByText("Also searched, not cited in the answer (2)").closest("details")!;
    expect(more).not.toHaveAttribute("open");
    // Cited passages are outside the collapsed section and keep the numbers the answer uses.
    expect(within(more).queryByText(/a\.pdf/)).toBeNull();
    expect(screen.getByText(/\[1\] a\.pdf/)).toBeInTheDocument();
    expect(screen.getByText(/\[3\] c\.pdf/)).toBeInTheDocument();
    // The others are still there, inside it, with their own numbers.
    expect(within(more).getByText(/\[2\] b\.pdf/)).toBeInTheDocument();
    expect(within(more).getByText(/\[4\] d\.pdf/)).toBeInTheDocument();
  });
  it("calls the list Searched, and says so, when the answer cites none of the passages", async () => {
    await askWith("The documents do not say.", [passage("a.pdf", 1, false), passage("b.pdf", 2, false)]);
    expect(screen.getByText("Searched")).toBeInTheDocument();
    expect(screen.getByText("None of these passages is cited in the answer.")).toBeInTheDocument();
    expect(screen.queryByText("Sources")).toBeNull();
    expect(screen.queryByText(/Also searched/)).toBeNull();
    expect(screen.getByText(/\[1\] a\.pdf/)).toBeInTheDocument();
    expect(screen.getByText(/\[2\] b\.pdf/)).toBeInTheDocument();
  });
  it("lists every passage as a source, as before, when the server does not say which are cited", async () => {
    await askWith("Leave is ten days.", [passage("a.pdf", 1), passage("b.pdf", 2)]);
    expect(screen.getByText("Sources")).toBeInTheDocument();
    expect(screen.queryByText(/Also searched/)).toBeNull();
    expect(screen.getByText(/\[2\] b\.pdf/)).toBeInTheDocument();
  });
  it("shows the question and the answer as two separate, labelled blocks, with the sources inside the answer", async () => {
    await askWith("Leave is ten days.", [passage("a.pdf", 1, true)]);
    const asked = screen.getByRole("article", { name: "You asked" });
    const reply = screen.getByRole("article", { name: "Answer" });
    expect(within(asked).getByText("You asked")).toBeInTheDocument();
    expect(within(asked).getByText("Q")).toBeInTheDocument();
    expect(within(asked).queryByText("Leave is ten days.")).toBeNull();
    expect(within(reply).getByText("Leave is ten days.")).toBeInTheDocument();
    expect(within(reply).getByText("Sources")).toBeInTheDocument();
    expect(within(reply).queryByText("Q")).toBeNull();
  });
  it("reports a query error and allows retry", async () => {
    custom = (path) => (path === "/rag/query" ? new Error("Retrieval unavailable") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Question" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
    await screen.findByText("Retrieval unavailable");
    expect(screen.getByRole("button", { name: "Ask documents" })).toBeEnabled();
  });
});

describe("Saved document questions", () => {
  const RAG = "/rag/query";
  const CID = "a".repeat(32);
  const ragBody = (n = 0) => JSON.parse((posts().filter(([path]) => path === RAG)[n][1] as RequestInit).body as string);
  const ask = async (text: string) => {
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
  };
  const reply = (answer: string, over: Record<string, unknown> = {}) => ({ answer, model: "m1", citations: [], corpus_seq: 1, history_saved: true, conversation_id: CID, message_seq: 2, ...over });
  const conversation = (over: Record<string, unknown> = {}) => ({ id: CID, title: "What is the return window?", origin: "documents", message_count: 2, created_at: "2026-12-07T09:00:00Z", updated_at: "2026-12-07T09:00:00Z", owner_id: "u1", shared: false, ...over });
  const detail = () => ({
    conversation: conversation(), can: { write: true, share: false, rename: true }, has_earlier: false,
    messages: [
      { seq: 1, role: "user", content: "What is the return window?", source: "documents", agent: null, metadata: {}, created_at: "2026-12-07T09:00:00Z" },
      { seq: 2, role: "assistant", content: "Thirty days.", source: "documents", agent: null, created_at: "2026-12-07T09:00:01Z",
        metadata: { model: "m1", citations: [{ filename: "handbook.pdf", location: "document", page_number: 2, version: 3, document_id: "d1", cited: true }] } }
    ]
  });
  const history = (items: unknown[]) => ({ items, next_cursor: null, has_more: false });
  const openHistory = async () => { fireEvent.click(screen.getByRole("button", { name: "History" })); };

  it("asks for the question to be saved, and the next question joins the same conversation", async () => {
    custom = (path) => (path === RAG ? reply("First answer.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await ask("First?");
    await screen.findByText("First answer.");
    expect(ragBody(0)).toEqual({ question: "First?", save_history: true });
    expect(screen.getByRole("button", { name: "Start a new chat" })).toBeInTheDocument();
    custom = (path) => (path === RAG ? reply("Second answer.", { message_seq: 4 }) : undefined);
    await ask("Second?");
    await screen.findByText("Second answer.");
    expect(ragBody(1)).toEqual({ question: "Second?", save_history: true, conversation_id: CID });
  });

  it("shows every question of the conversation, the newest first, each with its own answer", async () => {
    custom = (path) => (path === RAG ? reply("First answer.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await ask("First?");
    await screen.findByText("First answer.");
    custom = (path) => (path === RAG ? reply("Second answer.") : undefined);
    await ask("Second?");
    await screen.findByText("Second answer.");
    const asked = screen.getAllByRole("article", { name: "You asked" });
    expect(asked.map((node) => node.textContent)).toEqual([expect.stringContaining("Second?"), expect.stringContaining("First?")]);
    expect((screen.getByLabelText("Your question") as HTMLTextAreaElement).value).toBe("");
  });

  it("starts a new conversation on request", async () => {
    custom = (path) => (path === RAG ? reply("First answer.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await ask("First?");
    await screen.findByText("First answer.");
    fireEvent.click(screen.getByRole("button", { name: "Start a new chat" }));
    expect(screen.queryByText("First answer.")).toBeNull();
    await ask("Fresh?");
    await waitFor(() => expect(ragBody(1)).toEqual({ question: "Fresh?", save_history: true }));
  });

  it("says when an answer was shown but not saved", async () => {
    custom = (path) => (path === RAG ? reply("Unsaved answer.", { history_saved: false, conversation_id: null }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await ask("Q");
    await screen.findByText("Unsaved answer.");
    expect(screen.getByText(/was not saved to your history/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start a new chat" })).toBeNull();
  });

  it("lists past questions about documents only, newest first, and says when there are none", async () => {
    custom = (path) => (path.startsWith("/conversations/page") ? history([]) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    await screen.findByText("No saved questions yet");
    const listed = apiRequest.mock.calls.map(([path]) => String(path)).find((path) => path.startsWith("/conversations/page"))!;
    expect(listed).toContain("scope=mine");
    expect(listed).toContain("kind=documents");
  });

  it("never lists a chat or an agent run, even from a server that does not filter by kind", async () => {
    const chat = conversation({ id: "b".repeat(32), title: "Bangalore Weather Inquiry", origin: "chat" });
    const run = conversation({ id: "c".repeat(32), title: "India at a Glance", origin: "agent" });
    const untagged = conversation({ id: "d".repeat(32), title: "hello", origin: null });
    custom = (path) => path.startsWith("/conversations/page") ? history([chat, conversation(), run, untagged]) : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    await screen.findByRole("button", { name: /^What is the return window\?/ });
    for (const name of ["Bangalore Weather Inquiry", "India at a Glance", "hello"]) expect(screen.queryByText(name)).toBeNull();
  });

  it("says there is nothing saved when the server returned only chats", async () => {
    custom = (path) => path.startsWith("/conversations/page") ? history([conversation({ title: "Bangalore Weather Inquiry", origin: "chat" })]) : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    await screen.findByText("No saved questions yet");
    expect(screen.queryByText("Bangalore Weather Inquiry")).toBeNull();
  });

  it("opens a past conversation on the question tab with its answers and sources, and continues it", async () => {
    custom = (path) => path.startsWith("/conversations/page") ? history([conversation()]) : path.startsWith(`/conversations/${CID}`) ? detail() : path === RAG ? reply("A follow-up answer.") : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    fireEvent.click(await screen.findByRole("button", { name: /^What is the return window\?/ }));
    await screen.findByText("Thirty days.");
    expect(apiRequest).toHaveBeenCalledWith(`/conversations/${CID}?limit=400`);
    expect(screen.getByText(/\[1\] handbook\.pdf/)).toBeInTheDocument();
    expect(screen.getByText("The passage text is not kept in saved conversations. Open the document to read it.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open handbook.pdf (v3)" })).toHaveAttribute("href", "/app/documents/d1");
    await ask("And exchanges?");
    await screen.findByText("A follow-up answer.");
    expect(ragBody(0)).toEqual({ question: "And exchanges?", save_history: true, conversation_id: CID });
  });

  it("deletes a past conversation after asking, and clears it if it was the one open", async () => {
    let items = [conversation()];
    custom = (path, init) => {
      if (path.startsWith("/conversations/page")) return history(items);
      if (path === `/conversations/${CID}` && init?.method === "DELETE") { items = []; return {}; }
      if (path.startsWith(`/conversations/${CID}`)) return detail();
      return undefined;
    };
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    fireEvent.click(await screen.findByRole("button", { name: /^What is the return window\?/ }));
    await screen.findByText("Thirty days.");
    await openHistory();
    fireEvent.click(await screen.findByRole("button", { name: "Delete What is the return window?" }));
    expect(apiRequest).not.toHaveBeenCalledWith(`/conversations/${CID}`, { method: "DELETE" });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await screen.findByText("No saved questions yet");
    expect(apiRequest).toHaveBeenCalledWith(`/conversations/${CID}`, { method: "DELETE" });
    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    expect(screen.queryByText("Thirty days.")).toBeNull();
  });

  it("searches past questions by title", async () => {
    custom = (path) => (path.startsWith("/conversations/page") ? history([]) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    fireEvent.change(await screen.findByLabelText("Search past questions"), { target: { value: "refund" } });
    await waitFor(() => expect(apiRequest.mock.calls.some(([path]) => String(path).includes("kind=documents") && String(path).includes("query=refund"))).toBe(true));
  });

  it("offers a choice of model, sends the one chosen, and leaves it out for the default", async () => {
    custom = (path) => path === "/chat/models" ? { default: "m1", models: ["m1", "m2"], labels: { m2: "Model Two" } } : path === RAG ? reply("Answer.") : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    const picker = await screen.findByLabelText("Model");
    await ask("With the default?");
    await screen.findByText("Answer.");
    expect(ragBody(0)).toEqual({ question: "With the default?", save_history: true });
    fireEvent.change(picker, { target: { value: "m2" } });
    await ask("With the other?");
    await waitFor(() => expect(ragBody(1)).toEqual({ question: "With the other?", save_history: true, conversation_id: CID, model: "m2" }));
  });

  it("names the model that answered, under the answer, by the label the picker shows", async () => {
    custom = (path) => path === "/chat/models" ? { default: "m1", models: ["m1", "m2"], labels: { m1: "Model One" } } : path === RAG ? reply("Answer.") : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await screen.findByLabelText("Model");
    await ask("Q");
    await screen.findByText("Answer.");
    expect(within(screen.getByRole("article", { name: "Answer" })).getByText("Model One")).toBeInTheDocument();
  });

  it("shows what each answer used under it, and what the chat has used so far", async () => {
    custom = (path) => path === RAG ? reply("First answer.", { input_tokens: 700, output_tokens: 50, total_tokens: 750, latency_s: 2.1 }) : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    expect(screen.queryByLabelText("Tokens used in this chat")).toBeNull();
    await ask("First?");
    await screen.findByText("First answer.");
    expect(within(screen.getByRole("article", { name: "Answer" })).getByText("m1 · 750 tokens (700 sent, 50 written) · 2.1s")).toBeInTheDocument();
    expect(screen.getByLabelText("Tokens used in this chat")).toHaveTextContent("This chat: 1 answer · 750 tokens");
    custom = (path) => path === RAG ? reply("Second answer.", { message_seq: 4, input_tokens: 300, output_tokens: 20, total_tokens: 320, latency_s: 1.4 }) : undefined;
    await ask("Second?");
    await screen.findByText("Second answer.");
    expect(screen.getByLabelText("Tokens used in this chat")).toHaveTextContent("This chat: 2 answers · 1,070 tokens");
  });

  it("shows no tokens, and counts no answer, when the provider reported no usage", async () => {
    custom = (path) => path === RAG ? reply("Unmetered.", { input_tokens: null, output_tokens: null, total_tokens: null, latency_s: 1.2 }) : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await ask("Q");
    await screen.findByText("Unmetered.");
    const answer = screen.getByRole("article", { name: "Answer" });
    expect(answer).not.toHaveTextContent(/tokens/);
    expect(screen.queryByLabelText("Tokens used in this chat")).toBeNull();
  });

  it("shows the usage kept with a saved answer when its conversation is opened from History", async () => {
    const stored = detail();
    Object.assign(stored.messages[1].metadata, { input_tokens: 80, output_tokens: 43, total_tokens: 123, latency_s: 3.5 });
    custom = (path) => path.startsWith("/conversations/page") ? history([conversation()]) : path.startsWith(`/conversations/${CID}`) ? stored : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    fireEvent.click(await screen.findByRole("button", { name: /^What is the return window\?/ }));
    await screen.findByText("Thirty days.");
    expect(within(screen.getByRole("article", { name: "Answer" })).getByText("m1 · 123 tokens (80 sent, 43 written) · 3.5s")).toBeInTheDocument();
    expect(screen.getByLabelText("Tokens used in this chat")).toHaveTextContent("This chat: 1 answer · 123 tokens");
  });

  it("says nothing about tokens for a saved answer from before they were kept", async () => {
    custom = (path) => path.startsWith("/conversations/page") ? history([conversation()]) : path.startsWith(`/conversations/${CID}`) ? detail() : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await openHistory();
    fireEvent.click(await screen.findByRole("button", { name: /^What is the return window\?/ }));
    await screen.findByText("Thirty days.");
    expect(screen.getByRole("article", { name: "Answer" })).not.toHaveTextContent(/tokens/);
    expect(screen.queryByLabelText("Tokens used in this chat")).toBeNull();
  });

  describe("the reply style", () => {
    const chip = () => screen.getByRole("button", { name: /^Reply style/ });
    const open = () => fireEvent.click(chip());
    const panel = () => within(screen.getByRole("region", { name: "Reply style" }));
    const start = async () => { render(<DocumentsPage />); await screen.findByText("handbook.pdf"); };

    it("is on Standard to start, with the panel closed, and sends no style", async () => {
      custom = (path) => (path === RAG ? reply("Answer.") : undefined);
      await start();
      expect(chip()).toHaveTextContent("Standard");
      expect(chip()).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryByRole("region", { name: "Reply style" })).toBeNull();
      await ask("Q");
      await screen.findByText("Answer.");
      expect(ragBody(0)).toEqual({ question: "Q", save_history: true });
    });

    it("offers Standard, Precise, Balanced, Creative and Custom in plain words, with no technical terms", async () => {
      await start();
      open();
      expect(chip()).toHaveAttribute("aria-expanded", "true");
      for (const name of ["Standard", "Precise", "Balanced", "Creative", "Custom"]) expect(panel().getByRole("radio", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
      expect(panel().getByRole("radio", { name: /^Standard/ })).toBeChecked();
      expect(screen.getByText(/still drawn from your documents only/)).toBeInTheDocument();
      expect(screen.queryByText(/temperature|top p|top_p|max tokens/i)).toBeNull();
    });

    it("closes with Escape", async () => {
      await start();
      open();
      fireEvent.keyDown(panel().getByRole("radio", { name: /^Precise/ }), { key: "Escape" });
      expect(screen.queryByRole("region", { name: "Reply style" })).toBeNull();
    });

    it("sends the preset chosen by name, and remembers it in this browser", async () => {
      custom = (path) => (path === RAG ? reply("Answer.") : undefined);
      await start();
      open();
      fireEvent.click(panel().getByRole("radio", { name: /^Precise/ }));
      expect(chip()).toHaveTextContent("Precise");
      await ask("Q");
      await screen.findByText("Answer.");
      expect(ragBody(0)).toEqual({ question: "Q", save_history: true, style: "precise" });
      cleanup();
      await start();
      await waitFor(() => expect(chip()).toHaveTextContent("Precise"));
    });

    it("returns to Standard, which sends nothing again", async () => {
      custom = (path) => (path === RAG ? reply("Answer.") : undefined);
      await start();
      open();
      fireEvent.click(panel().getByRole("radio", { name: /^Creative/ }));
      fireEvent.click(panel().getByRole("radio", { name: /^Standard/ }));
      await ask("Q");
      await screen.findByText("Answer.");
      expect(ragBody(0)).toEqual({ question: "Q", save_history: true });
    });

    it("shows Custom's sliders only for Custom, and sends all three values as they were moved", async () => {
      custom = (path) => (path === RAG ? reply("Answer.") : undefined);
      await start();
      open();
      expect(screen.queryByRole("group", { name: "Custom settings" })).toBeNull();
      fireEvent.click(panel().getByRole("radio", { name: /^Custom/ }));
      expect(panel().getByLabelText("Variety of wording")).toBeEnabled();
      fireEvent.change(panel().getByLabelText("Creativity"), { target: { value: "0.3" } });
      fireEvent.change(panel().getByLabelText("Reply length"), { target: { value: "512" } });
      expect(panel().getByText("about 380 words at most")).toBeInTheDocument();
      await ask("Q");
      await screen.findByText("Answer.");
      expect(ragBody(0)).toEqual({ question: "Q", save_history: true, style: "custom", custom: { temperature: 0.3, top_p: 0.9, max_tokens: 512 } });
    });

    it("names the style under the answer, after the model", async () => {
      custom = (path) => (path === RAG ? reply("Answer.", { style: "precise", input_tokens: 700, output_tokens: 50, total_tokens: 750, latency_s: 2.1 }) : undefined);
      await start();
      await ask("Q");
      await screen.findByText("Answer.");
      expect(within(screen.getByRole("article", { name: "Answer" })).getByText("m1 · Precise · 750 tokens (700 sent, 50 written) · 2.1s")).toBeInTheDocument();
    });

    it("says when an answer was cut off at its length limit, and still keeps it", async () => {
      custom = (path) => (path === RAG ? reply("Revenue was 42 mil", { style: "precise", incomplete: "length", output_cap: 1024 }) : undefined);
      await start();
      await ask("Q");
      expect(await screen.findByText(/cut off at its length limit of 1024 tokens/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Start a new chat" })).toBeInTheDocument();
    });

    it("says when no text came back, without also saying the history failed", async () => {
      custom = (path) => (path === RAG ? reply("", { style: "precise", incomplete: "empty", history_saved: false, conversation_id: null, message_seq: null }) : undefined);
      await start();
      await ask("Q");
      expect(await screen.findByText(/The model returned no text/)).toBeInTheDocument();
      expect(screen.queryByText(/was not saved to your history/)).toBeNull();
    });

    it("says which setting the model did not take", async () => {
      custom = (path) => (path === RAG ? reply("Answer.", { style: "custom", style_ignored: ["top_p"] }) : undefined);
      await start();
      await ask("Q");
      expect(await screen.findByText("Variety of wording was not applied: this model accepts only one of creativity and variety.")).toBeInTheDocument();
    });

    it("shows the style kept with a saved answer when its conversation is opened from History", async () => {
      const stored = detail();
      Object.assign(stored.messages[1].metadata, { style: "creative", incomplete: "length" });
      custom = (path) => path.startsWith("/conversations/page") ? history([conversation()]) : path.startsWith(`/conversations/${CID}`) ? stored : undefined;
      await start();
      await openHistory();
      fireEvent.click(await screen.findByRole("button", { name: /^What is the return window\?/ }));
      await screen.findByText("Thirty days.");
      const answer = within(screen.getByRole("article", { name: "Answer" }));
      expect(answer.getByText("m1 · Creative")).toBeInTheDocument();
      expect(answer.getByText(/cut off at its length limit\./)).toBeInTheDocument();
    });
  });

  it("shows no model picker when there is nothing to choose between", async () => {
    custom = (path) => path === "/chat/models" ? { default: "m1", models: ["m1"] } : undefined;
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/chat/models"));
    expect(screen.queryByLabelText("Model")).toBeNull();
  });
});

describe("Tuning retrieval", () => {
  const OPTIONS = {
    chunk_size_default: 1200, chunk_size_min: 200, chunk_size_max: 4000, chunk_overlap_default: 150, max_overlap_share: 0.25,
    recommended_overlap_min: 0.1, recommended_overlap_max: 0.2, chars_per_token: 4, top_k_default: 5, top_k_max: 20
  };
  const RAG = "/rag/query";
  const reply = (over: Record<string, unknown> = {}) => ({ answer: "Answer.", model: "m1", citations: [], corpus_seq: 1, history_saved: true, conversation_id: "a".repeat(32), message_seq: 2, ...over });
  const serve = (answer: Record<string, unknown> = reply()) => { custom = (path) => (path === "/rag/retrieval-options" ? OPTIONS : path === RAG ? answer : undefined); };
  const ragBody = () => JSON.parse((posts().filter(([path]) => path === RAG)[0][1] as RequestInit).body as string);
  const start = async () => { render(<DocumentsPage />); await screen.findByText("handbook.pdf"); await screen.findByRole("button", { name: /^Search settings/ }); };
  const searchChip = () => screen.getByRole("button", { name: /^Search settings/ });
  const splitChip = () => screen.getByRole("button", { name: /^Document splitting/ });
  const search = () => within(screen.getByRole("region", { name: "Search settings" }));
  const splitting = () => within(screen.getByRole("region", { name: "Document splitting" }));
  const ask = async () => { fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Q" } }); fireEvent.click(screen.getByRole("button", { name: "Ask documents" })); await screen.findByText("Answer."); };
  const uploaded = async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf" }), headers: new Headers() });
    await choose("Contracts");
    dropFile();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalled());
    return bodyOfUpload();
  };

  it("offers neither control, and sends nothing extra, when the server does not say what it accepts", async () => {
    custom = (path) => (path === RAG ? reply() : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    expect(screen.queryByRole("button", { name: /^Search settings/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Document splitting/ })).toBeNull();
    expect(Array.from((await uploaded()).keys())).toEqual(["file", "collection_id"]);
    await ask();
    expect(ragBody()).toEqual({ question: "Q", save_history: true });
  });

  it("starts on the standard for both, with the panels closed", async () => {
    serve();
    await start();
    expect(searchChip()).toHaveTextContent("5 passages");
    expect(splitChip()).toHaveTextContent("Standard");
    expect(searchChip()).toHaveAttribute("aria-expanded", "false");
    expect(splitChip()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("region", { name: "Search settings" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Document splitting" })).toBeNull();
  });

  describe("splitting, chosen before the upload", () => {
    it("offers the quick settings and two sliders in plain words, with no technical terms", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      for (const name of ["Standard", "Shorter passages", "Longer passages"]) expect(splitting().getByRole("radio", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
      expect(splitting().getByRole("radio", { name: /^Standard/ })).toBeChecked();
      expect(splitting().getByLabelText("Passage length")).toHaveValue("1200");
      expect(splitting().getByLabelText("Overlap")).toHaveValue("150");
      expect(splitting().getByText("1,200 characters · about 230 words")).toBeInTheDocument();
      expect(splitting().getByText(/Passages of about 1,200 characters \(about 300 tokens, 230 words\), with 150 characters \(12.5%\) repeated at each boundary\./)).toBeInTheDocument();
      expect(screen.getByText(/Files already indexed keep the way they were cut/)).toBeInTheDocument();
      expect(screen.queryByText(/chunk_size|chunk_overlap|chunk size|top_k|min_score/i)).toBeNull();
    });

    it("closes with Escape", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.keyDown(splitting().getByRole("radio", { name: /^Standard/ }), { key: "Escape" });
      expect(screen.queryByRole("region", { name: "Document splitting" })).toBeNull();
    });

    it("sends nothing with an upload while it is on the standard", async () => {
      serve();
      await start();
      expect(Array.from((await uploaded()).keys())).toEqual(["file", "collection_id"]);
    });

    it("sends the quick setting chosen, both fields, and remembers it in this browser", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.click(splitting().getByRole("radio", { name: /^Shorter passages/ }));
      expect(splitChip()).toHaveTextContent("Shorter passages");
      const body = await uploaded();
      expect([body.get("chunk_size"), body.get("chunk_overlap")]).toEqual(["600", "90"]);
      expect(JSON.parse(window.localStorage.getItem("documents-splitting")!)).toEqual({ size: 600, overlap: 90 });
      cleanup();
      await start();
      await waitFor(() => expect(splitChip()).toHaveTextContent("Shorter passages"));
    });

    it("shortens the overlap's ceiling with the passage length, so the pair can never be one the server refuses", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      expect(splitting().getByLabelText("Overlap")).toHaveAttribute("max", "300");
      fireEvent.change(splitting().getByLabelText("Passage length"), { target: { value: "400" } });
      expect(splitting().getByLabelText("Overlap")).toHaveAttribute("max", "100");
      expect(splitting().getByLabelText("Overlap")).toHaveValue("100"); // 150 would have been 37.5%: cut back to the ceiling
      expect(splitChip()).toHaveTextContent("Custom · 400 / 100");
      const body = await uploaded();
      expect([body.get("chunk_size"), body.get("chunk_overlap")]).toEqual(["400", "100"]);
    });

    it.each([[200, "50"], [1200, "300"], [4000, "1000"]])("never lets the overlap slider go past a quarter of %i characters", async (size, ceiling) => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.change(splitting().getByLabelText("Passage length"), { target: { value: String(size) } });
      expect(splitting().getByLabelText("Overlap")).toHaveAttribute("max", ceiling);
    });

    it("advises on an overlap above the usual range, and still allows it", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.change(splitting().getByLabelText("Passage length"), { target: { value: "1000" } });
      fireEvent.change(splitting().getByLabelText("Overlap"), { target: { value: "250" } });
      expect(splitting().getByText(/Above 20%, passages mostly repeat each other/)).toBeInTheDocument();
      const body = await uploaded();
      expect([body.get("chunk_size"), body.get("chunk_overlap")]).toEqual(["1000", "250"]);
    });

    it("returns to the standard, which sends nothing again and forgets the choice", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.click(splitting().getByRole("radio", { name: /^Longer passages/ }));
      expect(window.localStorage.getItem("documents-splitting")).not.toBeNull();
      fireEvent.click(splitting().getByRole("button", { name: "Reset to standard" }));
      expect(splitChip()).toHaveTextContent("Standard");
      expect(window.localStorage.getItem("documents-splitting")).toBeNull();
      expect(Array.from((await uploaded()).keys())).toEqual(["file", "collection_id"]);
    });

    it("ignores a remembered choice the server would now refuse", async () => {
      window.localStorage.setItem("documents-splitting", JSON.stringify({ size: 100, overlap: 0 }));
      serve();
      await start();
      expect(splitChip()).toHaveTextContent("Standard");
      expect(Array.from((await uploaded()).keys())).toEqual(["file", "collection_id"]);
    });

    it("sends the same choice for every file of a batch", async () => {
      serve();
      await start();
      fireEvent.click(splitChip());
      fireEvent.click(splitting().getByRole("radio", { name: /^Shorter passages/ }));
      authenticatedFetch.mockImplementation(async () => ({ json: async () => doc({}), headers: new Headers() }));
      await choose("Contracts");
      fireEvent.drop(screen.getByTestId("upload-card"), { dataTransfer: { files: [new File(["x"], "a.pdf"), new File(["y"], "b.pdf")] } });
      await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(2));
      for (const [, init] of authenticatedFetch.mock.calls) expect([(init as { body: FormData }).body.get("chunk_size"), (init as { body: FormData }).body.get("chunk_overlap")]).toEqual(["600", "90"]);
    });
  });

  describe("search, chosen per question", () => {
    it("offers passages to use and a minimum match in plain words", async () => {
      serve();
      await start();
      fireEvent.click(searchChip());
      expect(search().getByLabelText("Passages to use")).toHaveValue("5");
      expect(search().getByLabelText("Minimum match")).toHaveValue("0");
      expect(search().getByText(/Off: the best passages found are used/)).toBeInTheDocument();
      expect(search().getByText(/up to about 1,500 tokens of passages are sent with each question/)).toBeInTheDocument();
      expect(screen.queryByText(/top_k|min_score|reranker|rerank score/i)).toBeNull();
    });

    it("closes with Escape", async () => {
      serve();
      await start();
      fireEvent.click(searchChip());
      fireEvent.keyDown(search().getByLabelText("Passages to use"), { key: "Escape" });
      expect(screen.queryByRole("region", { name: "Search settings" })).toBeNull();
    });

    it("sends nothing at the defaults", async () => {
      serve();
      await start();
      await ask();
      expect(ragBody()).toEqual({ question: "Q", save_history: true });
    });

    it("sends only what was changed, and shows it on the chip", async () => {
      serve();
      await start();
      fireEvent.click(searchChip());
      fireEvent.change(search().getByLabelText("Passages to use"), { target: { value: "8" } });
      expect(searchChip()).toHaveTextContent("8 passages");
      expect(search().getByText(/up to about 2,400 tokens/)).toBeInTheDocument();
      await ask();
      expect(ragBody()).toEqual({ question: "Q", save_history: true, top_k: 8 });
    });

    it("sends the minimum match as a share of 0 to 1, and says what it does", async () => {
      serve();
      await start();
      fireEvent.click(searchChip());
      fireEvent.change(search().getByLabelText("Minimum match"), { target: { value: "40" } });
      expect(searchChip()).toHaveTextContent("5 passages · at least 40%");
      expect(search().getByText(/fewer than 40% of your question's words are left out, which saves their tokens/)).toBeInTheDocument();
      await ask();
      expect(ragBody()).toEqual({ question: "Q", save_history: true, min_score: 0.4 });
    });

    it("remembers the choice in this browser and returns to the defaults on reset", async () => {
      serve();
      await start();
      fireEvent.click(searchChip());
      fireEvent.change(search().getByLabelText("Passages to use"), { target: { value: "3" } });
      expect(JSON.parse(window.localStorage.getItem("documents-search-settings")!)).toEqual({ topK: 3, minMatch: 0 });
      cleanup();
      await start();
      await waitFor(() => expect(searchChip()).toHaveTextContent("3 passages"));
      fireEvent.click(searchChip());
      fireEvent.click(search().getByRole("button", { name: "Reset search settings" }));
      expect(searchChip()).toHaveTextContent("5 passages");
      expect(window.localStorage.getItem("documents-search-settings")).toBeNull();
    });

    it("tells the person when passages below their minimum were left out", async () => {
      serve(reply({ set_aside: 2 }));
      await start();
      await ask();
      expect(await screen.findByText("2 passages below your minimum match were left out.")).toBeInTheDocument();
    });

    it("says nothing about passages left out when none were", async () => {
      serve();
      await start();
      await ask();
      expect(screen.queryByText(/below your minimum match/)).toBeNull();
    });

    it("shows the server's own words when nothing reached the minimum", async () => {
      custom = (path) => (path === "/rag/retrieval-options" ? OPTIONS : path === RAG ? new ApiError("No passage matched at least 90% of your question's words. Lower the minimum match to see weaker passages.", 404) : undefined);
      await start();
      fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Q" } });
      fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
      expect(await screen.findByText(/Lower the minimum match to see weaker passages/)).toBeInTheDocument();
    });
  });
});

describe("Deleting a file from search", () => {
  const admin = { update: true, publish: true, delete: true };
  const gone = (id: string) => (path: string, init?: RequestInit) => (path === `/rag/documents/${id}` && init?.method === "DELETE" ? {} : undefined);
  const deleteCalls = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "DELETE");

  it("offers no delete to someone the server did not allow it", async () => {
    documents = [doc({ can: { update: true, publish: false, delete: false } }), doc({ document_id: "d2", filename: "contract.docx" })]; // the second carries no `can` at all
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    expect(screen.queryByRole("button", { name: /^Delete / })).toBeNull();
  });

  it("asks before deleting, and sends nothing until it is confirmed", async () => {
    documents = [doc({ can: admin })];
    custom = gone("d1");
    render(<DocumentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete handbook.pdf" }));
    expect(screen.getByRole("alertdialog", { name: "Delete handbook.pdf" })).toBeInTheDocument();
    expect(deleteCalls()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByText("handbook.pdf")).toBeInTheDocument();
    expect(deleteCalls()).toHaveLength(0);
  });

  it("deletes the file, drops it from the list and the totals, and says it is no longer searched", async () => {
    documents = [doc({ can: admin }), doc({ document_id: "d2", filename: "contract.docx", chunk_count: 5, can: admin })];
    custom = gone("d1");
    render(<DocumentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete handbook.pdf" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete file" }));
    await screen.findByText("handbook.pdf was deleted. Questions no longer search it.");
    expect(apiRequest).toHaveBeenCalledWith("/rag/documents/d1", { method: "DELETE" });
    expect(screen.queryByRole("button", { name: "Delete handbook.pdf" })).toBeNull();
    expect(screen.getByText("contract.docx")).toBeInTheDocument();
    expect(screen.getByLabelText("Library totals").textContent).toMatch(/1 documents/);
  });

  it("shows the server's refusal and keeps the file", async () => {
    documents = [doc({ can: admin })];
    custom = (path, init) => (init?.method === "DELETE" ? new ApiError("Only an administrator can delete a document.", 403) : undefined);
    render(<DocumentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete handbook.pdf" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete file" }));
    await screen.findByText("Only an administrator can delete a document.");
    expect(screen.getByText("handbook.pdf")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("reloads the list when the file turns out to be gone already", async () => {
    documents = [doc({ can: admin })];
    custom = (path, init) => {
      if (init?.method !== "DELETE") return undefined;
      documents = [];
      return new ApiError("Not found.", 404);
    };
    render(<DocumentsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete handbook.pdf" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete file" }));
    await screen.findByText("Not found.");
    await waitFor(() => expect(screen.queryByText("handbook.pdf")).toBeNull());
  });
});

describe("Uploading into a workspace's collection", () => {
  it("sends nothing until a collection is chosen, and says so", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    dropFile();
    expect(await screen.findByText("Choose a folder to upload into first.")).toBeInTheDocument();
    expect(authenticatedFetch).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Upload into")).toHaveFocus();
    // The Upload documents button asks the same instead of opening the file picker.
    fireEvent.click(screen.getByRole("button", { name: "Upload documents" }));
    expect(authenticatedFetch).not.toHaveBeenCalled();
  });

  it("takes the \"choose a collection\" warning away once a collection is chosen", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    dropFile();
    expect(await screen.findByText("Choose a folder to upload into first.")).toBeInTheDocument();
    await choose("Contracts");
    expect(screen.queryByText("Choose a folder to upload into first.")).toBeNull();
  });

  it("sends the chosen collection with the file, and nothing named visibility", async () => {
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf" }), headers: new Headers() });
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
    const body = bodyOfUpload();
    expect(body.get("collection_id")).toBe("c1");
    expect((body.get("file") as File).name).toBe("new.pdf");
    expect(body.has("visibility")).toBe(false);
  });

  it("offers a member only the workspace collections they may write to, grouped by workspace, with no General", async () => {
    collections = [coll("c1", "Contracts", "p1"), coll("c2", "Read only", "p1", { can: { write: false, manage: false } }), coll("general", "General", null, { can: { write: true, manage: false } }), coll("c9", "Board papers", null)];
    render(<DocumentsPage />);
    const select = await screen.findByLabelText("Upload into");
    await waitFor(() => expect(within(select).getAllByRole("option").length).toBeGreaterThan(1));
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a folder", "Contracts"]);
    expect(within(select).getByRole("group", { name: "Workspace: Finance" })).toBeInTheDocument();
    expect(within(select).queryByRole("option", { name: /General|Board papers/ })).toBeNull();
  });

  it("makes an administrator choose a workspace, then a collection in it, with no General and no legacy choice", async () => {
    collections = [coll("c1", "Contracts", "p1"), coll("w1", "Watched files", "p1"), coll("c3", "Hiring", "p2"), coll("general", "General", null)];
    workspaces = [{ ...space("p1", "Finance"), watch_collection_id: "w1" }, space("p2", "People")];
    render(<DocumentsPage isAdmin />);
    const workspace = await screen.findByLabelText("Upload to workspace");
    await waitFor(() => expect(within(workspace).getAllByRole("option").length).toBe(3));
    expect(within(workspace).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a workspace", "Finance", "People"]);
    const collection = screen.getByLabelText("Upload into");
    expect(collection).toBeDisabled();
    expect(screen.getByText("Files go into the chosen workspace's uploads folder and are indexed straight away.")).toBeInTheDocument();
    fireEvent.change(workspace, { target: { value: "p1" } });
    // The workspace's watched-folder collection is where it starts; General is never offered.
    expect(screen.getByLabelText("Upload into")).toHaveValue("w1");
    expect(within(screen.getByLabelText("Upload into")).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a folder", "Contracts", "Watched files"]);
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf" }), headers: new Headers() });
    fireEvent.change(screen.getByLabelText("Upload into"), { target: { value: "c1" } });
    dropFile();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
    expect(bodyOfUpload().get("collection_id")).toBe("c1");
  });

  it("keeps the administrator's Upload documents button disabled until a workspace and collection are chosen", async () => {
    collections = [coll("c1", "Contracts", "p1")];
    render(<DocumentsPage isAdmin />);
    await screen.findByText("handbook.pdf");
    await waitFor(() => expect(within(screen.getByLabelText("Upload to workspace")).getAllByRole("option").length).toBe(2));
    expect(screen.getByRole("button", { name: "Upload documents" })).toBeDisabled();
    dropFile();
    expect(authenticatedFetch).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Upload to workspace"), { target: { value: "p1" } });
    expect(screen.getByRole("button", { name: "Upload documents" })).toBeEnabled();
  });

  it("shows the server's words when the upload is refused (403) or the collection is not there (404)", async () => {
    authenticatedFetch.mockRejectedValueOnce(new ApiError("Documents go into a workspace's collection. Choose one, or ask an administrator.", 403));
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    await choose("Contracts");
    dropFile();
    expect(await screen.findByText("Documents go into a workspace's collection. Choose one, or ask an administrator.")).toBeInTheDocument();
    authenticatedFetch.mockRejectedValueOnce(new ApiError("Not found.", 404));
    dropFile("again.pdf");
    expect(await screen.findByText("Not found.")).toBeInTheDocument();
    // A 404 means the list is out of date: it is read again.
    await waitFor(() => expect(apiRequest.mock.calls.filter(([path]) => path === "/rag/collections").length).toBeGreaterThan(1));
  });
});

describe("Creating a collection from the Documents screen", () => {
  it("is offered inline when a workspace has no collection: a workspace and a name, sent without any visibility", async () => {
    collections = [];
    workspaces = [space("p1", "Finance"), space("p2", "People")];
    custom = (path, init) => (path === "/rag/collections" && init?.method === "POST" ? coll("c5", "Contracts", "p2") : undefined);
    authenticatedFetch.mockResolvedValue({ json: async () => doc({ document_id: "d3", filename: "new.pdf" }), headers: new Headers() });
    render(<DocumentsPage />);
    const form = await screen.findByRole("form", { name: "Create a folder" });
    expect(screen.getByText(/You have no folder to upload into yet/)).toBeInTheDocument();
    const create = within(form).getByRole("button", { name: "Create folder" });
    expect(create).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Folder name"), { target: { value: "  Contracts " } });
    expect(create).toBeDisabled(); // a workspace is required too
    const select = within(form).getByLabelText("Workspace");
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a workspace", "Finance", "People"]);
    fireEvent.change(select, { target: { value: "p2" } });
    expect(create).toBeEnabled();
    fireEvent.click(create);
    await screen.findByText("The folder Contracts was created in People.");
    expect(posts()).toEqual([["/rag/collections", { method: "POST", body: JSON.stringify({ name: "Contracts", project_id: "p2" }) }]]);
    expect(JSON.parse(String((posts()[0][1] as RequestInit).body))).not.toHaveProperty("visibility");
    // The new collection is chosen for the upload.
    expect(screen.getByLabelText("Upload into")).toHaveValue("c5");
    dropFile();
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
    expect(bodyOfUpload().get("collection_id")).toBe("c5");
  });

  it("chooses the only workspace for the person, and still needs a name", async () => {
    collections = [];
    render(<DocumentsPage />);
    const form = await screen.findByRole("form", { name: "Create a folder" });
    expect(within(form).getByLabelText("Workspace")).toHaveValue("p1");
    expect(within(form).getByRole("button", { name: "Create folder" })).toBeDisabled();
  });

  it("is a button when collections exist, and shows the form on request", async () => {
    render(<DocumentsPage />);
    await screen.findByLabelText("Upload into");
    expect(screen.queryByRole("form", { name: "Create a folder" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Create a folder" }));
    expect(screen.getByRole("form", { name: "Create a folder" })).toBeInTheDocument();
  });

  it("shows the server's reason when it refuses", async () => {
    collections = [];
    custom = (path, init) => (path === "/rag/collections" && init?.method === "POST" ? new ApiError("A collection with that name already exists.", 409) : undefined);
    render(<DocumentsPage />);
    const form = await screen.findByRole("form", { name: "Create a folder" });
    fireEvent.change(within(form).getByLabelText("Folder name"), { target: { value: "Contracts" } });
    fireEvent.click(within(form).getByRole("button", { name: "Create folder" }));
    expect(await screen.findByText("A collection with that name already exists.")).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Create a folder" })).toBeInTheDocument();
  });

  it("offers no creation to someone with no workspace to put one in, and says who to ask", async () => {
    collections = [];
    workspaces = [space("p1", "Finance", false)];
    render(<DocumentsPage />);
    expect(await screen.findByText(/You are not in a workspace with a folder yet/)).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Create a folder" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Create a folder" })).toBeNull();
  });
});

describe("Legacy collections that are not in a workspace", () => {
  beforeEach(() => {
    collections = [coll("c1", "Contracts", "p1"), coll("general", "General", null, { can: { write: true, manage: false } })];
    workspaces = [space("p1", "Finance"), space("p2", "People")];
  });
  const panel = async () => within(await screen.findByRole("region", { name: "Folders" }));

  it("says so in a note on the collection", async () => {
    render(<DocumentsPage />);
    const row = (await (await panel()).findByText("General")).closest("li") as HTMLElement;
    expect(within(row).getByText("Not in a workspace (legacy). An administrator moves it into one.")).toBeInTheDocument();
    const normal = (await panel()).getByText("Contracts").closest("li") as HTMLElement;
    expect(within(normal).queryByText(/legacy/)).toBeNull();
    expect(within(normal).getByText(/Finance/)).toBeInTheDocument();
  });

  const GENERAL_DOCS = () => [doc({ document_id: "g1", filename: "a.pdf", collection_id: "general" }), doc({ document_id: "g2", filename: "b.pdf" }), doc({ document_id: "g3", filename: "c.pdf", collection_id: "general" }), doc({ document_id: "k1", filename: "kept.pdf", collection_id: "c1" })];
  const withLegacyDocs = () => {
    documents = GENERAL_DOCS();
    collections = [coll("c1", "Contracts", "p1", { document_count: 1, can: { write: true, manage: false } }), coll("general", "General", null, { can: { write: true, manage: false }, document_count: 3 }), coll("old", "Old files", null, { document_count: 4 })];
  };

  it("offers General no move of the whole collection, and an empty legacy one only a hint", async () => {
    documents = [];
    collections = [coll("c1", "Contracts", "p1", { can: { write: true, manage: false } }), coll("general", "General", null), coll("old", "Old files", null)];
    render(<DocumentsPage isAdmin />);
    const view = await panel();
    await view.findByText("General");
    expect(view.queryByRole("button", { name: /Move to workspace: (General|Old files)/ })).toBeNull();
    expect(view.queryByRole("button", { name: /Move .*document/ })).toBeNull();
    expect(view.getAllByText("No documents to move. Create a new folder in a workspace instead.")).toHaveLength(2);
  });

  it("shows an administrator-only way to move, and a non-administrator nothing new", async () => {
    withLegacyDocs();
    render(<DocumentsPage />);
    const view = await panel();
    await view.findByText("General");
    expect(view.queryByRole("button", { name: /Move/ })).toBeNull();
    expect(view.queryByText(/No documents to move/)).toBeNull();
    cleanup();
    render(<DocumentsPage isAdmin />);
    expect(await (await panel()).findByRole("button", { name: "Move to workspace: Old files" })).toBeInTheDocument();
  });

  it("moves the documents of General one by one into a workspace collection, with progress and a confirmation text", async () => {
    withLegacyDocs();
    render(<DocumentsPage isAdmin />);
    fireEvent.click(await (await panel()).findByRole("button", { name: "Move the documents of General to a workspace" }));
    expect(screen.getByRole("button", { name: "Move 3 documents" })).toBeDisabled(); // a workspace and a collection are required
    fireEvent.change(screen.getByLabelText("Workspace to move the documents to"), { target: { value: "p1" } });
    expect((screen.getByLabelText("Folder to move the documents into") as HTMLSelectElement).value).toBe("c1"); // the workspace's first collection
    expect(screen.getByText("Moves 3 documents from General into Contracts in Finance. Everyone in that workspace will be able to read them; people outside it will not.")).toBeInTheDocument();
    expect(posts().filter(([path]) => String(path).endsWith("/documents") && String(path).startsWith("/rag/collections/"))).toEqual([]); // nothing before the confirmation
    fireEvent.click(screen.getByRole("button", { name: "Move 3 documents" }));
    await screen.findByText("3 documents were moved into Contracts in Finance.");
    expect(posts().map(([path, init]) => [path, (init as RequestInit).body])).toEqual([
      ["/rag/collections/c1/documents", JSON.stringify({ document_id: "g1" })],
      ["/rag/collections/c1/documents", JSON.stringify({ document_id: "g2" })],
      ["/rag/collections/c1/documents", JSON.stringify({ document_id: "g3" })]
    ]); // the document of another collection is not touched
  });

  it("stops at the first document the server refuses, says how many were moved and why, and reads the lists again", async () => {
    withLegacyDocs();
    custom = (path, init) => (path === "/rag/collections/c1/documents" && init?.method === "POST" && String(init.body).includes("g2") ? new ApiError("You may not move this document.", 403) : undefined);
    render(<DocumentsPage isAdmin />);
    fireEvent.click(await (await panel()).findByRole("button", { name: "Move the documents of General to a workspace" }));
    fireEvent.change(screen.getByLabelText("Workspace to move the documents to"), { target: { value: "p1" } });
    fireEvent.click(screen.getByRole("button", { name: "Move 3 documents" }));
    expect(await screen.findByText("Moved 1 of 3. Stopped at b.pdf: You may not move this document.")).toBeInTheDocument();
    expect(posts()).toHaveLength(2); // g3 is never tried
    expect(apiRequest.mock.calls.filter(([path]) => path === "/rag/documents").length).toBeGreaterThan(1);
  });

  it("states what moving a whole named collection does, with its numbers, and calls the server only after the confirmation", async () => {
    withLegacyDocs();
    custom = (path, init) => (path === "/rag/collections/old/move" && init?.method === "POST" ? coll("old", "Old files", "p2") : undefined);
    render(<DocumentsPage isAdmin />);
    fireEvent.click(await (await panel()).findByRole("button", { name: "Move to workspace: Old files" }));
    const select = screen.getByLabelText("Workspace to move Old files to");
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a workspace", "Finance", "People"]);
    expect(screen.getByRole("button", { name: "Move" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "p2" } });
    expect(screen.getByText("Moves Old files and its 4 documents into People. Access will follow that workspace's people from now on.")).toBeInTheDocument();
    expect(posts()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Confirm move" }));
    await screen.findByText("The folder Old files was moved to People.");
    expect(posts()).toEqual([["/rag/collections/old/move", { method: "POST", body: JSON.stringify({ project_id: "p2" }) }]]);
  });

  it("shows the server's reason when a move is refused", async () => {
    withLegacyDocs();
    custom = (path, init) => (path === "/rag/collections/old/move" && init?.method === "POST" ? new ApiError("Not found.", 404) : undefined);
    render(<DocumentsPage isAdmin />);
    fireEvent.click(await (await panel()).findByRole("button", { name: "Move to workspace: Old files" }));
    fireEvent.change(screen.getByLabelText("Workspace to move Old files to"), { target: { value: "p1" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm move" }));
    expect(await screen.findByText("Not found.")).toBeInTheDocument();
  });

  it("disables the move, with a hint, when the organization has no workspace yet", async () => {
    withLegacyDocs();
    workspaces = [];
    render(<DocumentsPage isAdmin />);
    const view = await panel();
    expect(await view.findByRole("button", { name: "Move to workspace" })).toBeDisabled();
    expect(view.getByRole("button", { name: "Move 3 documents" })).toBeDisabled();
    expect(view.getAllByText("Create a workspace first.")).toHaveLength(2);
  });

  it("offers no move on a collection that is already in a workspace and that the caller does not manage", async () => {
    collections = [coll("c1", "Contracts", "p1", { can: { write: true, manage: false } })];
    render(<DocumentsPage isAdmin />);
    const view = await panel();
    await view.findByText("Contracts");
    expect(view.queryByRole("button", { name: /Move/ })).toBeNull();
  });

  it("lets a manager of a workspace collection move it to another workspace, but not to the one it is in", async () => {
    render(<DocumentsPage />);
    fireEvent.click(await (await panel()).findByRole("button", { name: "Move to workspace: Contracts" }));
    const select = screen.getByLabelText("Workspace to move Contracts to");
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a workspace", "People"]);
  });
});

describe("There is nothing to grant on a collection", () => {
  it("never calls a collection's members or groups routes, and shows no role or sharing controls for one", async () => {
    collections = [coll("c1", "Contracts", "p1"), coll("general", "General", null)];
    render(<DocumentsPage isAdmin />);
    await screen.findByRole("region", { name: "Folders" });
    expect(screen.queryByText(/visibility|open to everyone|restricted|share/i)).toBeNull();
    expect(screen.queryByRole("combobox", { name: /role/i })).toBeNull();
    expect(apiRequest.mock.calls.some(([path]) => /^\/rag\/collections\/[^/]+\/(members|groups)/.test(String(path)))).toBe(false);
  });
});

describe("The watch folder of a workspace", () => {
  it("shows no watch folder block, even to an administrator", async () => {
    workspaces = [{ ...space("p1", "Finance"), watch_collection_id: "w1", watch_folder: "workspaces/org_1/p1/watch/" }];
    render(<DocumentsPage isAdmin />);
    await screen.findByText("handbook.pdf");
    await screen.findByRole("region", { name: "Folders" });
    expect(screen.queryByRole("region", { name: "Watch folders" })).toBeNull();
    expect(screen.queryByText(/SeaweedFS/)).toBeNull();
  });

  it("marks the watched collection and offers no rename, delete or move on it", async () => {
    collections = [coll("c1", "Contracts", "p1"), coll("w1", "Watched files", "p1")];
    workspaces = [{ ...space("p1", "Finance"), watch_collection_id: "w1" }, space("p2", "People")];
    render(<DocumentsPage isAdmin />);
    const panel = within(await screen.findByRole("region", { name: "Folders" }));
    const watched = (await panel.findByText("Watched files")).closest("li") as HTMLElement;
    expect(within(watched).getByText("Watched folder")).toBeInTheDocument();
    expect(within(watched).queryByRole("button")).toBeNull();
    const normal = panel.getByText("Contracts").closest("li") as HTMLElement;
    expect(within(normal).queryByText("Watched folder")).toBeNull();
    expect(within(normal).getByRole("button", { name: "Move to workspace: Contracts" })).toBeInTheDocument();
  });
});

describe("Following a conversation about documents", () => {
  const RAG = "/rag/query";
  const CID = "b".repeat(32);
  const ragBody = (n: number) => JSON.parse((posts().filter(([path]) => path === RAG)[n][1] as RequestInit).body as string);
  const ask = (text: string) => {
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Ask documents" }));
  };
  const passage = (document_id: string, filename: string, cited = true) => ({ chunk_id: `c-${document_id}`, filename, location: "document", excerpt: "Text.", score: 0.5, page_number: 1, version: 1, document_id, cited });
  const reply = (answer: string, over: Record<string, unknown> = {}) => ({ answer, model: "m1", citations: [passage("d-apple", "apple.pdf")], corpus_seq: 1, history_saved: true, conversation_id: CID, message_seq: 2, ...over });
  const chip = () => screen.queryByLabelText("Where follow-up questions search");

  it("offers nothing before the conversation has an answer that cites a file", async () => {
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    expect(chip()).toBeNull();
  });

  it("says where the next follow-up is searched first, once an answer has cited a file", async () => {
    custom = (path) => (path === RAG ? reply("Apple designs the iPhone.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Tell me about Apple Inc.");
    await screen.findByText("Apple designs the iPhone.");
    expect(chip()).toHaveTextContent("Follow-up questions search first in apple.pdf. Other documents join when they match too, or take over when nothing there fits.");
    expect(screen.getByRole("button", { name: "Search all documents" })).toHaveAttribute("aria-pressed", "false");
  });

  it("names only the passages the answer cited, not everything that was searched", async () => {
    custom = (path) => (path === RAG ? reply("Apple designs the iPhone.", { citations: [passage("d-apple", "apple.pdf", true), passage("d-paper", "paper.pdf", false)] }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Tell me about Apple Inc.");
    await screen.findByText("Apple designs the iPhone.");
    expect(chip()).toHaveTextContent("apple.pdf");
    expect(chip()).not.toHaveTextContent("paper.pdf");
  });

  it("offers nothing when the answer was not saved, because there is no thread for the server to follow", async () => {
    custom = (path) => (path === RAG ? reply("Unsaved.", { history_saved: false, conversation_id: null }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Q");
    await screen.findByText("Unsaved.");
    expect(chip()).toBeNull();
  });

  it("searches everything for the next question when asked to, and says so until it is turned back", async () => {
    custom = (path) => (path === RAG ? reply("Apple designs the iPhone.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Tell me about Apple Inc.");
    await screen.findByText("Apple designs the iPhone.");

    fireEvent.click(screen.getByRole("button", { name: "Search all documents" }));
    expect(chip()).toHaveTextContent("Follow-up questions search all your documents.");
    expect(screen.getByRole("button", { name: "Focus on this chat's documents" })).toHaveAttribute("aria-pressed", "true");

    custom = (path) => (path === RAG ? reply("Second.", { message_seq: 4 }) : undefined);
    ask("And the attention paper?");
    await screen.findByText("Second.");
    expect(ragBody(1)).toEqual({ question: "And the attention paper?", save_history: true, conversation_id: CID, search_all: true });

    fireEvent.click(screen.getByRole("button", { name: "Focus on this chat's documents" }));
    custom = (path) => (path === RAG ? reply("Third.", { message_seq: 6 }) : undefined);
    ask("Back to Apple?");
    await screen.findByText("Third.");
    expect(ragBody(2)).toEqual({ question: "Back to Apple?", save_history: true, conversation_id: CID });
  });

  it("goes back to searching the chat's documents first in a new chat", async () => {
    custom = (path) => (path === RAG ? reply("Apple designs the iPhone.") : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Tell me about Apple Inc.");
    await screen.findByText("Apple designs the iPhone.");
    fireEvent.click(screen.getByRole("button", { name: "Search all documents" }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new chat" }));
    expect(chip()).toBeNull();

    custom = (path) => (path === RAG ? reply("Fresh.") : undefined);
    ask("A fresh question");
    await screen.findByText("Fresh.");
    expect(ragBody(1)).toEqual({ question: "A fresh question", save_history: true }); // no search_all carried over
    expect(chip()).toHaveTextContent("Follow-up questions search first in apple.pdf"); // and the toggle is back to its start
  });

  it("shows how a follow-up was understood under the question, and where it searched", async () => {
    custom = (path) => (path === RAG ? reply("Revenue was 394 billion.", { understood_as: "Key facts about Apple Inc.", searched_in: ["apple.pdf"] }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Give me only the key facts");
    await screen.findByText("Revenue was 394 billion.");
    expect(screen.getByText("Understood as: Key facts about Apple Inc.")).toBeInTheDocument();
    expect(screen.getByText("Searched only in this chat's documents: apple.pdf.")).toBeInTheDocument();
  });

  it("says when other documents were added because they matched the question too", async () => {
    custom = (path) => (path === RAG ? reply("Both companies.", { searched_in: ["apple.pdf"], widened: true, citations: [passage("d-apple", "apple.pdf"), passage("d-msft", "msft.pdf")] }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("Compare Apple with Microsoft");
    await screen.findByText("Both companies.");
    expect(screen.getByText("Searched this chat's documents first (apple.pdf) and added other documents that also matched.")).toBeInTheDocument();
    expect(screen.queryByText(/Searched only in/)).toBeNull();
  });

  it("says when the chat's documents held nothing relevant and everything was searched", async () => {
    custom = (path) => (path === RAG ? reply("It weighs tokens.", { focus_missed: true, citations: [passage("d-paper", "paper.pdf")] }) : undefined);
    render(<DocumentsPage />);
    await screen.findByText("handbook.pdf");
    ask("What does attention do?");
    await screen.findByText("It weighs tokens.");
    expect(screen.getByText("Nothing relevant in this chat's documents, so all your documents were searched.")).toBeInTheDocument();
    expect(screen.queryByText(/Understood as/)).toBeNull();
  });
});
