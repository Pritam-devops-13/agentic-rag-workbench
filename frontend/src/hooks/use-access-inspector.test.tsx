import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BOB_RESULT, FIN_RESULT } from "@/lib/access-inspector-fixture";
import type { InspectorResult } from "@/lib/access-inspector";
import { ApiError } from "@/lib/api";

import { useAccessInspector } from "./use-access-inspector";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const BOB = "/org/access/subject?kind=person&id=bob&scope=access&page=1&page_size=10";
const FIN = "/org/access/subject?kind=group&id=fin&scope=access&page=1&page_size=10";
const reads = (path: string) => apiRequest.mock.calls.filter(([called]) => called === path);
const writes = () => apiRequest.mock.calls.filter(([called]) => !String(called).startsWith("/org/access/subject"));

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("useAccessInspector", () => {
  it("asks nothing while nobody is chosen", async () => {
    const { result } = renderHook(() => useAccessInspector(null));
    await act(async () => { await Promise.resolve(); });
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ result: null, pending: false, error: null });
  });

  it("reads the request it is given and shows the answer", async () => {
    apiRequest.mockResolvedValue(BOB_RESULT);
    const { result } = renderHook(() => useAccessInspector(BOB));
    expect(result.current.pending).toBe(true);
    await waitFor(() => expect(result.current.result).toEqual(BOB_RESULT));
    expect(result.current.pending).toBe(false);
    expect(apiRequest).toHaveBeenCalledWith(BOB);
  });

  it("keeps the previous answer on screen, marked pending, while the next request is on its way", async () => {
    let release: (value: InspectorResult) => void = () => undefined;
    apiRequest.mockImplementation((path: string) => (path === BOB ? Promise.resolve(BOB_RESULT) : new Promise<InspectorResult>((resolve) => { release = resolve; })));
    const { result, rerender } = renderHook(({ path }) => useAccessInspector(path), { initialProps: { path: BOB } });
    await waitFor(() => expect(result.current.result).toEqual(BOB_RESULT));

    rerender({ path: FIN });
    expect(result.current.result).toBe(BOB_RESULT);
    expect(result.current.pending).toBe(true);
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith(FIN));

    await act(async () => { release(FIN_RESULT); });
    await waitFor(() => expect(result.current.result).toEqual(FIN_RESULT));
    expect(result.current.pending).toBe(false);
  });

  it("applies only the newest answer when an older one arrives late", async () => {
    const answers: Record<string, (value: InspectorResult) => void> = {};
    apiRequest.mockImplementation((path: string) => new Promise<InspectorResult>((resolve) => { answers[path] = resolve; }));
    const { result, rerender } = renderHook(({ path }) => useAccessInspector(path), { initialProps: { path: BOB } });
    await waitFor(() => expect(answers[BOB]).toBeDefined());
    rerender({ path: FIN });
    await waitFor(() => expect(answers[FIN]).toBeDefined());
    await act(async () => { answers[FIN](FIN_RESULT); });
    await act(async () => { answers[BOB](BOB_RESULT); });
    expect(result.current.result).toEqual(FIN_RESULT);
  });

  it("says why when the request is refused, and shows nobody else's answer in its place", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === BOB) return BOB_RESULT;
      throw new ApiError("That person or group was not found.", 404);
    });
    const { result, rerender } = renderHook(({ path }) => useAccessInspector(path), { initialProps: { path: BOB } });
    await waitFor(() => expect(result.current.result).not.toBeNull());
    rerender({ path: FIN });
    await waitFor(() => expect(result.current.error).toBe("That person or group was not found."));
    expect(result.current.result).toBeNull();
    expect(result.current.pending).toBe(false);
  });

  describe("changing a direct role", () => {
    async function open() {
      apiRequest.mockImplementation(async (path: string) => (path === BOB ? BOB_RESULT : undefined));
      const hook = renderHook(() => useAccessInspector(BOB));
      await waitFor(() => expect(hook.result.current.result).not.toBeNull());
      return hook;
    }

    it("makes the call for the subject, then reads the same request again with nothing pending, the cell busy until then", async () => {
      const updated: InspectorResult = { ...BOB_RESULT, summary: { ...BOB_RESULT.summary, groups: 5 } };
      let release: (value: InspectorResult) => void = () => undefined;
      apiRequest.mockImplementation((path: string) => {
        if (path !== BOB) return Promise.resolve(undefined);
        return reads(BOB).length === 1 ? Promise.resolve(BOB_RESULT) : new Promise<InspectorResult>((resolve) => { release = resolve; });
      });
      const { result } = renderHook(() => useAccessInspector(BOB));
      await waitFor(() => expect(result.current.result).not.toBeNull());

      let done: Promise<boolean> = Promise.resolve(false);
      act(() => { done = result.current.change({ kind: "project", id: "p1" }, "editor", "Bob Roy on Finance"); });
      await waitFor(() => expect(reads(BOB)).toHaveLength(2));
      expect(writes()).toEqual([["/projects/p1/members", { method: "POST", body: JSON.stringify({ user_id: "bob", role: "editor" }) }]]);
      expect(result.current.busy).toEqual(["project:p1"]);
      expect(result.current.pending).toBe(false);
      expect(result.current.result).toBe(BOB_RESULT);

      await act(async () => { release(updated); expect(await done).toBe(true); });
      expect(result.current.result).toEqual(updated);
      expect(result.current.busy).toEqual([]);
    });

    it("removes with a DELETE, using the group's id for a group", async () => {
      apiRequest.mockImplementation(async (path: string) => (path === FIN ? FIN_RESULT : undefined));
      const { result } = renderHook(() => useAccessInspector(FIN));
      await waitFor(() => expect(result.current.result).not.toBeNull());
      await act(async () => void (await result.current.change({ kind: "project", id: "p1" }, null, "Finance team on Finance")));
      expect(writes()).toEqual([["/projects/p1/groups/fin", { method: "DELETE" }]]);
      expect(writes().some(([path]) => String(path).startsWith("/rag/collections"))).toBe(false);
    });

    it("shows the server's reason when refused, does not read again, and can dismiss it", async () => {
      const { result } = await open();
      apiRequest.mockImplementation(async (path: string) => {
        if (path === BOB) return BOB_RESULT;
        throw new ApiError("Only an owner of the workspace can do that.", 403);
      });
      let ok = true;
      await act(async () => { ok = await result.current.change({ kind: "project", id: "p1" }, "owner", "Bob Roy on Finance"); });
      expect(ok).toBe(false);
      expect(result.current.failure).toEqual({ key: "project:p1", message: "Could not change Bob Roy on Finance. Only an owner of the workspace can do that." });
      expect(result.current.busy).toEqual([]);
      expect(reads(BOB)).toHaveLength(1);
      act(() => result.current.dismissFailure());
      expect(result.current.failure).toBeNull();
    });

    it("says the change was saved when only the refresh after it fails, and keeps the answer", async () => {
      apiRequest.mockImplementation(async (path: string) => {
        if (path !== BOB) return undefined;
        if (reads(BOB).length > 1) throw new ApiError("Temporarily unavailable.", 503);
        return BOB_RESULT;
      });
      const { result } = renderHook(() => useAccessInspector(BOB));
      await waitFor(() => expect(result.current.result).not.toBeNull());
      await act(async () => void (await result.current.change({ kind: "project", id: "p1" }, "owner", "Bob Roy on Finance")));
      expect(result.current.error).toBe("The change was saved, but the page could not be refreshed. Temporarily unavailable.");
      expect(result.current.result).toEqual(BOB_RESULT);
    });

    it("does nothing before there is a subject to change", async () => {
      const { result } = renderHook(() => useAccessInspector(null));
      let ok = true;
      await act(async () => { ok = await result.current.change({ kind: "project", id: "p1" }, "owner", "x"); });
      expect(ok).toBe(false);
      expect(apiRequest).not.toHaveBeenCalled();
    });
  });
});
