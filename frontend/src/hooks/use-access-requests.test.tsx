import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import { emptyDraft, type AccessRequest } from "@/lib/access-requests";

import { APPROVALS_CHANGED, useAdminRequests, useDecide, useMyRequests, usePendingApprovals, useSubmitRequest, useWorkspaceAgents, useWorkspaceMembers } from "./use-access-requests";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const request = (extra: Partial<AccessRequest> = {}): AccessRequest => ({
  id: "r1", kind: "add_member", status: "pending", project_id: "p1", project_name: "Finance", requester_id: "u1", requester_name: "Ada", requester_email: "ada@example.com",
  subject_email: "bob@example.com", subject_user_id: null, subject_name: null, agent_name: null, agent_purpose: null, reason: "He joins",
  created_at: "2026-11-02T09:00:00Z", decided_by: null, decided_by_name: null, decided_at: null, decision_note: null, outcome: null, waiting_for_sign_in: false, ...extra
});
const paths = () => apiRequest.mock.calls.map(([path, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(path)}`);

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("useMyRequests", () => {
  it("lists the caller's own requests and reads them again on refresh", async () => {
    apiRequest.mockResolvedValue([request()]);
    const { result } = renderHook(() => useMyRequests());
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.requests).toHaveLength(1));
    expect(result.current).toMatchObject({ loading: false, failure: null });
    act(() => result.current.refresh());
    await waitFor(() => expect(paths()).toEqual(["GET /access-requests/mine", "GET /access-requests/mine"]));
    expect(result.current.requests).toHaveLength(1);
  });

  it("says why the list could not be read", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("down", 503); });
    const { result } = renderHook(() => useMyRequests());
    await waitFor(() => expect(result.current.failure?.kind).toBe("unavailable"));
    expect(result.current.loading).toBe(false);
  });
});

describe("useAdminRequests", () => {
  it("asks for the status, and for none when the filter is all", async () => {
    apiRequest.mockResolvedValue([]);
    const { result, rerender } = renderHook(({ filter }: { filter: "pending" | "all" | "rejected" }) => useAdminRequests(filter), { initialProps: { filter: "pending" } });
    await waitFor(() => expect(result.current.loaded).toBe(true));
    rerender({ filter: "all" });
    await waitFor(() => expect(paths()).toContain("GET /access-requests"));
    rerender({ filter: "rejected" });
    await waitFor(() => expect(paths()).toContain("GET /access-requests?status=rejected"));
    expect(paths()[0]).toBe("GET /access-requests?status=pending");
  });

  it("never shows the rows of the previous filter while the next is loading", async () => {
    apiRequest.mockResolvedValueOnce([request({ id: "old" })]);
    const { result, rerender } = renderHook(({ filter }: { filter: "pending" | "rejected" }) => useAdminRequests(filter), { initialProps: { filter: "pending" } });
    await waitFor(() => expect(result.current.requests).toHaveLength(1));
    apiRequest.mockReturnValueOnce(new Promise(() => undefined));
    rerender({ filter: "rejected" });
    expect(result.current.requests).toEqual([]);
    expect(result.current.loading).toBe(true);
  });
});

describe("usePendingApprovals", () => {
  it("does nothing for someone who may not decide", () => {
    const { result } = renderHook(() => usePendingApprovals(false));
    expect(result.current).toBeNull();
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("counts the pending requests and reads again when a decision is announced", async () => {
    apiRequest.mockResolvedValueOnce([request(), request({ id: "r2" })]);
    const { result } = renderHook(() => usePendingApprovals(true));
    await waitFor(() => expect(result.current).toBe(2));
    apiRequest.mockResolvedValueOnce([request()]);
    act(() => { window.dispatchEvent(new Event(APPROVALS_CHANGED)); });
    await waitFor(() => expect(result.current).toBe(1));
    expect(paths()).toEqual(["GET /access-requests?status=pending", "GET /access-requests?status=pending"]);
  });

  it("shows no count when the read fails", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("down", 500); });
    const { result } = renderHook(() => usePendingApprovals(true));
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(result.current).toBeNull();
  });
});

describe("useWorkspaceMembers", () => {
  it("reads nothing until a workspace is chosen, then lists its people", async () => {
    apiRequest.mockResolvedValue([{ user_id: "u2", name: "Bob", email: "b@x.io", role: "member" }]);
    const { result, rerender } = renderHook(({ id }: { id: string | null }) => useWorkspaceMembers(id), { initialProps: { id: null } as { id: string | null } });
    expect(result.current).toMatchObject({ members: [], loading: false });
    expect(apiRequest).not.toHaveBeenCalled();
    rerender({ id: "p1" });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.members).toHaveLength(1));
    expect(paths()).toEqual(["GET /projects/p1/members"]);
  });

  it("says why the people could not be listed", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("no", 403); });
    const { result } = renderHook(() => useWorkspaceMembers("p1"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("forbidden"));
  });
});

describe("useSubmitRequest", () => {
  it("posts the built request and returns what the server stored", async () => {
    apiRequest.mockResolvedValue(request());
    const { result } = renderHook(() => useSubmitRequest());
    let stored: AccessRequest | null = null;
    await act(async () => { stored = await result.current.submit({ ...emptyDraft("add_member", "p1"), reason: " He joins ", subjectEmail: "bob@example.com" }); });
    expect(stored).toMatchObject({ id: "r1" });
    expect(apiRequest).toHaveBeenCalledWith("/projects/p1/access-requests", { method: "POST", body: JSON.stringify({ kind: "add_member", reason: "He joins", subject_email: "bob@example.com" }) });
    expect(result.current.failure).toBeNull();
  });

  it("keeps the server's explanation of a conflict, and clears it", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("Bob is already in this workspace.", 409); });
    const { result } = renderHook(() => useSubmitRequest());
    let stored: AccessRequest | null = request();
    await act(async () => { stored = await result.current.submit({ ...emptyDraft("add_member", "p1"), reason: "He joins", subjectEmail: "bob@example.com" }); });
    expect(stored).toBeNull();
    expect(result.current.failure).toEqual({ kind: "conflict", message: "Bob is already in this workspace." });
    act(() => result.current.clear());
    expect(result.current.failure).toBeNull();
  });
});

describe("useDecide", () => {
  it("approves with a note, and announces it", async () => {
    apiRequest.mockResolvedValue(request({ status: "approved" }));
    const heard = vi.fn();
    window.addEventListener(APPROVALS_CHANGED, heard);
    const { result } = renderHook(() => useDecide());
    let outcome: unknown;
    await act(async () => { outcome = await result.current.decide("r1", "approve", " ok "); });
    window.removeEventListener(APPROVALS_CHANGED, heard);
    expect(outcome).toMatchObject({ request: { status: "approved" } });
    expect(apiRequest).toHaveBeenCalledWith("/access-requests/r1/approve", { method: "POST", body: JSON.stringify({ note: "ok" }) });
    expect(heard).toHaveBeenCalledTimes(1);
    expect(result.current.busyId).toBeNull();
  });

  it("sends no body without a note, and marks the request busy meanwhile", async () => {
    let finish: (value: AccessRequest) => void = () => undefined;
    apiRequest.mockReturnValue(new Promise<AccessRequest>((resolve) => { finish = resolve; }));
    const { result } = renderHook(() => useDecide());
    let done: Promise<unknown> = Promise.resolve();
    act(() => { done = result.current.decide("r1", "reject", "  "); });
    expect(result.current.busyId).toBe("r1");
    await act(async () => { finish(request({ status: "rejected" })); await done; });
    expect(apiRequest).toHaveBeenCalledWith("/access-requests/r1/reject", { method: "POST" });
    expect(result.current.busyId).toBeNull();
  });

  it("reports a request that was already decided (409)", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("Already decided.", 409); });
    const { result } = renderHook(() => useDecide());
    let outcome: unknown;
    await act(async () => { outcome = await result.current.decide("r1", "approve", ""); });
    expect(outcome).toMatchObject({ failure: { kind: "conflict" } });
  });
});

describe("useWorkspaceAgents", () => {
  const listed = [{ name: "triage", project_id: "p1" }, { name: "billing", project_id: "p1" }, { name: "legal", project_id: "p2" }, { name: "everyone", project_id: null }, { name: "platform-agent" }];

  it("asks for nothing while no workspace is chosen", () => {
    const { result } = renderHook(() => useWorkspaceAgents(null));
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toEqual({ agents: [], loading: false, failure: null });
  });

  it("lists only the agents of the chosen workspace, by name, and follows a change of workspace without asking again", async () => {
    apiRequest.mockResolvedValue(listed);
    const { result, rerender } = renderHook(({ id }: { id: string | null }) => useWorkspaceAgents(id), { initialProps: { id: "p1" as string | null } });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.agents).toEqual(["billing", "triage"]));
    rerender({ id: "p2" });
    expect(result.current.agents).toEqual(["legal"]);
    rerender({ id: "p9" });
    expect(result.current.agents).toEqual([]);
    expect(paths()).toEqual(["GET /agents"]);
  });

  it("says why the agents could not be read", async () => {
    apiRequest.mockRejectedValue(new ApiError("down", 503));
    const { result } = renderHook(() => useWorkspaceAgents("p1"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("unavailable"));
    expect(result.current.loading).toBe(false);
  });
});
