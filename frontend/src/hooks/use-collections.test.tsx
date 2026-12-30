import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";

import { useCollections } from "./use-collections";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const FINANCE: Workspace = { id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } };
const PAYROLL: Collection = { id: "c1", name: "Payroll", project_id: "p1", document_count: 2, can: { write: true, manage: true } };
const GENERAL: Collection = { id: "general", name: "General", project_id: null, document_count: 4, can: { write: true, manage: false } };

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/rag/collections" && !init?.method) return [PAYROLL, GENERAL];
    if (path === "/projects") return [FINANCE];
    return undefined;
  });
}
const writes = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method);

async function ready() {
  const hook = renderHook(() => useCollections());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("useCollections", () => {
  it("reads the collections and the workspaces, legacy ones included", async () => {
    serve();
    const { result } = await ready();
    expect(result.current.collections).toEqual([PAYROLL, GENERAL]);
    expect(result.current.workspaces).toEqual([FINANCE]);
    expect(result.current.error).toBeNull();
  });

  it("says why the collections could not be read, and carries on without workspaces when they cannot be", async () => {
    serve((path) => (path === "/rag/collections" ? new ApiError("Documents are not enabled.", 403) : path === "/projects" ? new ApiError("Workspaces are not enabled.", 503) : undefined));
    const { result } = await ready();
    expect(result.current.error).toBe("Documents are not enabled.");
    expect(result.current.workspaces).toEqual([]);
  });

  it("creates a collection with the workspace and the name, no visibility, and adds it to the list", async () => {
    const made: Collection = { id: "c2", name: "Contracts", project_id: "p1", document_count: 0, can: { write: true, manage: true } };
    serve((path, init) => (path === "/rag/collections" && init?.method === "POST" ? made : undefined));
    const { result } = await ready();
    let outcome: Awaited<ReturnType<typeof result.current.create>> | undefined;
    await act(async () => { outcome = await result.current.create("p1", "Contracts"); });
    expect(outcome).toEqual({ ok: true, value: made });
    expect(writes()).toEqual([["/rag/collections", { method: "POST", body: JSON.stringify({ name: "Contracts", project_id: "p1" }) }]]);
    expect(result.current.collections.map((item) => item.id)).toEqual(["c1", "general", "c2"]);
    expect(result.current.busy).toBeNull();
  });

  it("passes on the server's own words when a create is refused", async () => {
    serve((path, init) => (path === "/rag/collections" && init?.method === "POST" ? new ApiError("Not found.", 404) : undefined));
    const { result } = await ready();
    let outcome: Awaited<ReturnType<typeof result.current.create>> | undefined;
    await act(async () => { outcome = await result.current.create("p9", "Contracts"); });
    expect(outcome).toEqual({ ok: false, message: "Not found." });
    expect(result.current.collections).toHaveLength(2);
  });

  it("moves a collection to a workspace (the workspace only), then reads the list again", async () => {
    let moved = false;
    serve((path, init) => {
      if (path === "/rag/collections/general/move" && init?.method === "POST") { moved = true; return { ...GENERAL, project_id: "p1" }; }
      if (path === "/rag/collections" && !init?.method && moved) return [PAYROLL, { ...GENERAL, project_id: "p1" }];
      return undefined;
    });
    const { result } = await ready();
    await act(async () => { await result.current.move(GENERAL, "p1"); });
    expect(writes()).toEqual([["/rag/collections/general/move", { method: "POST", body: JSON.stringify({ project_id: "p1" }) }]]);
    expect(result.current.collections.find((item) => item.id === "general")?.project_id).toBe("p1");
  });

  it("reports a refused move in the server's words", async () => {
    serve((path, init) => (path.endsWith("/move") && init?.method === "POST" ? new ApiError("You may not edit that workspace.", 403) : undefined));
    const { result } = await ready();
    let outcome: Awaited<ReturnType<typeof result.current.move>> | undefined;
    await act(async () => { outcome = await result.current.move(GENERAL, "p1"); });
    expect(outcome).toEqual({ ok: false, message: "You may not edit that workspace." });
    expect(result.current.busy).toBeNull();
  });

  it("has no call for a collection's members or groups", async () => {
    serve();
    const { result } = await ready();
    expect(Object.keys(result.current).sort()).toEqual(["busy", "collections", "create", "error", "loading", "move", "moveDocument", "reload", "workspaces"]);
  });

  it("moves one document into a collection with its id in the body, and passes the server's reason on when refused", async () => {
    serve((path, init) => (path === "/rag/collections/c1/documents" && init?.method === "POST" ? (String(init.body).includes("bad") ? new ApiError("Not allowed.", 403) : { id: "c1" }) : undefined));
    const { result } = await ready();
    let moved: Awaited<ReturnType<typeof result.current.moveDocument>> | undefined;
    await act(async () => { moved = await result.current.moveDocument("c1", "d1"); });
    expect(moved).toEqual({ ok: true, value: null });
    expect(apiRequest).toHaveBeenCalledWith("/rag/collections/c1/documents", { method: "POST", body: JSON.stringify({ document_id: "d1" }) });
    await act(async () => { moved = await result.current.moveDocument("c1", "bad"); });
    expect(moved).toEqual({ ok: false, message: "Not allowed." });
  });
});
