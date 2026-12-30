import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useBookmarks } from "./use-bookmarks";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const mark = (seq: number, excerpt = `question ${seq}`) => ({ seq, excerpt, created_at: "2026-11-13T00:00:00Z" });
const A = "a".repeat(32);
const B = "b".repeat(32);

beforeEach(() => { apiRequest.mockReset(); });

describe("useBookmarks", () => {
  it("has none, and asks for none, while the chat is not saved", () => {
    const { result } = renderHook(() => useBookmarks(null));

    expect(result.current.items).toEqual([]);
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("loads the bookmarks of the saved conversation", async () => {
    apiRequest.mockResolvedValue([mark(1), mark(3)]);
    const { result } = renderHook(() => useBookmarks(A));

    await waitFor(() => expect(result.current.items.map((item) => item.seq)).toEqual([1, 3]));
    expect(apiRequest).toHaveBeenCalledWith(`/conversations/${A}/bookmarks`);
    expect(result.current.has(3)).toBe(true);
    expect(result.current.has(5)).toBe(false);
    expect(result.current.has(undefined)).toBe(false);
  });

  it("never shows one conversation's bookmarks in another", async () => {
    apiRequest.mockImplementation(async (path: string) => (path.includes(A) ? [mark(1)] : new Promise(() => {})));
    const { result, rerender } = renderHook(({ id }) => useBookmarks(id), { initialProps: { id: A as string | null } });
    await waitFor(() => expect(result.current.items).toHaveLength(1));

    rerender({ id: B }); // B's list has not arrived yet

    expect(result.current.items).toEqual([]);
    rerender({ id: null });
    expect(result.current.items).toEqual([]);
  });

  it("shows an added bookmark at once, then the server's version of it", async () => {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => (init?.method === "PUT" ? mark(3, "from the server") : []));
    const { result } = renderHook(() => useBookmarks(A));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(1));

    await act(async () => { await result.current.add(3, "typed here"); });

    expect(apiRequest).toHaveBeenCalledWith(`/conversations/${A}/bookmarks/3`, { method: "PUT" });
    expect(result.current.items).toEqual([mark(3, "from the server")]);
  });

  it("takes an added bookmark back and says why when the server refuses", async () => {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new Error("A conversation can hold 100 bookmarks. Remove one to add another.");
      return [];
    });
    const { result } = renderHook(() => useBookmarks(A));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(1));

    await act(async () => { await result.current.add(3, "typed here"); });

    expect(result.current.items).toEqual([]);
    expect(result.current.error).toMatch(/100 bookmarks/);
    act(() => result.current.dismissError());
    expect(result.current.error).toBeNull();
  });

  it("removes a bookmark at once and puts it back if the server refuses", async () => {
    let fail = false;
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "DELETE") { if (fail) throw new Error("nope"); return undefined; }
      return [mark(1), mark(3)];
    });
    const { result } = renderHook(() => useBookmarks(A));
    await waitFor(() => expect(result.current.items).toHaveLength(2));

    await act(async () => { await result.current.remove(1); });
    expect(apiRequest).toHaveBeenCalledWith(`/conversations/${A}/bookmarks/1`, { method: "DELETE" });
    expect(result.current.items.map((item) => item.seq)).toEqual([3]);

    fail = true;
    await act(async () => { await result.current.remove(3); });
    expect(result.current.items.map((item) => item.seq)).toEqual([3]); // put back
    expect(result.current.error).toBe("nope");
  });

  it("stays empty, and does not break, when the answer is not a list", async () => {
    apiRequest.mockResolvedValue({ items: [], next_cursor: null });
    const { result } = renderHook(() => useBookmarks(A));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(1));

    await waitFor(() => expect(result.current.items).toEqual([]));
    expect(result.current.has(1)).toBe(false); // would throw if the list were the object
  });

  it("says so when the list cannot be loaded, and stays empty", async () => {
    apiRequest.mockRejectedValue(new Error("down"));
    const { result } = renderHook(() => useBookmarks(A));

    await waitFor(() => expect(result.current.error).toBe("Bookmarks could not be loaded."));
    expect(result.current.items).toEqual([]);
  });

  it("does nothing to the server when the chat is not saved", async () => {
    const { result } = renderHook(() => useBookmarks(null));

    await act(async () => { await result.current.add(1, "q"); await result.current.remove(1); });

    expect(apiRequest).not.toHaveBeenCalled();
  });
});
