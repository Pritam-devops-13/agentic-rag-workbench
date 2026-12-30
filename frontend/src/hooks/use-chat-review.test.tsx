import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";

import { useMyWorkspaces, useOpenedChat, useOwnsWorkspace, useReadList, useReviewNotice } from "./use-chat-review";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("useReviewNotice", () => {
  it("gives the text when the notice is on", async () => {
    apiRequest.mockResolvedValue({ enabled: true, text: "Administrators may read chats." });
    const { result } = renderHook(() => useReviewNotice());
    await waitFor(() => expect(result.current).toBe("Administrators may read chats."));
    expect(apiRequest).toHaveBeenCalledWith("/chat-review/notice");
  });

  it("gives nothing when it is off, when the call fails, and when the answer is not understood", async () => {
    apiRequest.mockResolvedValueOnce({ enabled: false, text: "Hidden" });
    const off = renderHook(() => useReviewNotice());
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(1));
    expect(off.result.current).toBeNull();

    apiRequest.mockRejectedValueOnce(new ApiError("down", 503));
    const failed = renderHook(() => useReviewNotice());
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(2));
    expect(failed.result.current).toBeNull();

    apiRequest.mockResolvedValueOnce({ items: [] });
    const odd = renderHook(() => useReviewNotice());
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(3));
    expect(odd.result.current).toBeNull();
  });
});

describe("useReadList", () => {
  it("asks for nothing while there is no path", () => {
    const { result } = renderHook(() => useReadList<{ id: string }>(null, "org-list"));
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ items: [], loaded: false, loading: false, failure: null });
  });

  it("lists the rows and reads again on refresh", async () => {
    apiRequest.mockResolvedValue([{ id: "a" }]);
    const { result } = renderHook(() => useReadList<{ id: string }>("/org/chats?limit=25&offset=0", "org-list"));
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.items).toEqual([{ id: "a" }]));
    act(() => result.current.refresh());
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(2));
  });

  it("never shows the rows of the previous path while the next is loading", async () => {
    apiRequest.mockResolvedValueOnce([{ id: "old" }]);
    const { result, rerender } = renderHook(({ path }: { path: string }) => useReadList<{ id: string }>(path, "org-list"), { initialProps: { path: "/a" } });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    apiRequest.mockImplementationOnce(() => new Promise(() => undefined));
    rerender({ path: "/b" });
    expect(result.current).toMatchObject({ items: [], loaded: false, loading: true });
  });

  it("says why it could not be read", async () => {
    apiRequest.mockRejectedValue(new ApiError("no", 403));
    const { result } = renderHook(() => useReadList("/org/chats", "org-list"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("forbidden"));
    expect(result.current.loading).toBe(false);
  });

  it("treats an answer that is not a list as an empty one", async () => {
    apiRequest.mockResolvedValue({ enabled: false });
    const { result } = renderHook(() => useReadList("/x", "mine"));
    await waitFor(() => expect(result.current.loaded).toBe(true));
    expect(result.current.items).toEqual([]);
  });
});

describe("useOpenedChat", () => {
  it("reads nothing until it is given a path", async () => {
    apiRequest.mockResolvedValue({ conversation_id: "c1" });
    const { result, rerender } = renderHook(({ path }: { path: string | null }) => useOpenedChat<{ conversation_id: string }>(path, "org-open"), { initialProps: { path: null as string | null } });
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ chat: null, loading: false, failure: null });
    rerender({ path: "/org/chats/c1" });
    await waitFor(() => expect(result.current.chat).toEqual({ conversation_id: "c1" }));
    expect(apiRequest).toHaveBeenCalledTimes(1);
  });

  it("says what failed in the words of opening, and tries again", async () => {
    apiRequest.mockRejectedValueOnce(new ApiError("down", 503));
    const { result } = renderHook(() => useOpenedChat("/org/chats/c1", "org-open"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("unavailable"));
    expect(result.current.failure?.message).toMatch(/nothing was shown/i);
    apiRequest.mockResolvedValueOnce({ conversation_id: "c1" });
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.chat).toEqual({ conversation_id: "c1" }));
    expect(result.current.failure).toBeNull();
  });

  it("reads a missing chat as nothing to show", async () => {
    apiRequest.mockRejectedValue(new ApiError("gone", 404));
    const { result } = renderHook(() => useOpenedChat("/org/chats/c1", "org-open"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("not_found"));
  });
});

describe("useOwnsWorkspace", () => {
  const workspace = (manage: boolean) => ({ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage } });

  it("is true when at least one workspace can be managed", async () => {
    apiRequest.mockResolvedValue([workspace(false), workspace(true)]);
    const { result } = renderHook(() => useOwnsWorkspace(true));
    await waitFor(() => expect(result.current).toBe(true));
    expect(apiRequest).toHaveBeenCalledWith("/projects");
  });

  it("is false when none can, or the call fails", async () => {
    apiRequest.mockResolvedValueOnce([workspace(false)]);
    const none = renderHook(() => useOwnsWorkspace(true));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(1));
    expect(none.result.current).toBe(false);
    apiRequest.mockRejectedValueOnce(new ApiError("off", 503));
    const failed = renderHook(() => useOwnsWorkspace(true));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(2));
    expect(failed.result.current).toBe(false);
  });

  it("asks nothing when it is not enabled", () => {
    const { result } = renderHook(() => useOwnsWorkspace(false));
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toBe(false);
  });
});

describe("useMyWorkspaces", () => {
  const workspace = (manage: boolean) => ({ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage } });

  it("counts the workspaces and says whether one is owned, from a single request", async () => {
    apiRequest.mockResolvedValue([workspace(false), workspace(true)]);
    const { result } = renderHook(() => useMyWorkspaces(true));
    expect(result.current.state.status).toBe("loading");
    await waitFor(() => expect(result.current.state).toEqual({ status: "ready", count: 2, owns: true }));
    expect(apiRequest).toHaveBeenCalledTimes(1);
  });

  it("reports none as ready with a count of zero, and a failure as failed (never as none)", async () => {
    apiRequest.mockResolvedValueOnce([]);
    const none = renderHook(() => useMyWorkspaces(true));
    await waitFor(() => expect(none.result.current.state).toEqual({ status: "ready", count: 0, owns: false }));
    apiRequest.mockRejectedValueOnce(new ApiError("off", 503));
    const failed = renderHook(() => useMyWorkspaces(true));
    await waitFor(() => expect(failed.result.current.state.status).toBe("failed"));
  });

  it("asks again on retry, keeping the settled answer while it does", async () => {
    apiRequest.mockResolvedValueOnce([]);
    const { result } = renderHook(() => useMyWorkspaces(true));
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    apiRequest.mockResolvedValueOnce([workspace(false)]);
    act(() => result.current.retry());
    expect(result.current.checking).toBe(true);
    expect(result.current.state.status).toBe("ready");
    await waitFor(() => expect(result.current.state).toEqual({ status: "ready", count: 1, owns: false }));
    expect(result.current.checking).toBe(false);
  });

  it("is idle and asks nothing when it is not enabled", () => {
    const { result } = renderHook(() => useMyWorkspaces(false));
    expect(result.current.state.status).toBe("idle");
    expect(apiRequest).not.toHaveBeenCalled();
  });
});
