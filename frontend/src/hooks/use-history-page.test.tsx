import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useHistoryPage } from "./use-history-page";

const request = vi.fn();
vi.mock("@/lib/api", () => ({ apiRequest: (...args: unknown[]) => request(...args) }));

describe("history pagination", () => {
  it("appends pages, retains rows after failure, retries the cursor and resets for filters", async () => {
    request.mockReset();
    request.mockResolvedValueOnce({ items: ["first"], next_cursor: "next+token", has_more: true });
    const { result, rerender } = renderHook(({ path }) => useHistoryPage<string>(path), { initialProps: { path: "/history?scope=mine" } });
    await waitFor(() => expect(result.current.items).toEqual(["first"]));
    request.mockRejectedValueOnce(new Error("Temporary failure"));
    await act(async () => { await result.current.loadMore(); });
    expect(result.current.items).toEqual(["first"]);
    expect(result.current.hasMore).toBe(true);
    request.mockResolvedValueOnce({ items: ["second"], next_cursor: null, has_more: false });
    await act(async () => { await result.current.loadMore(); });
    expect(request.mock.lastCall?.[0]).toContain("cursor=next%2Btoken");
    expect(result.current.items).toEqual(["first", "second"]);
    expect(result.current.hasMore).toBe(false);
    request.mockResolvedValueOnce({ items: ["shared"], next_cursor: null, has_more: false });
    rerender({ path: "/history?scope=shared" });
    await waitFor(() => expect(result.current.items).toEqual(["shared"]));
  });

  it("keeps the rows on screen while the same list is refreshed, but empties for a different one", async () => {
    request.mockReset();
    request.mockResolvedValueOnce({ items: ["old title"], next_cursor: null, has_more: false });
    const { result, rerender } = renderHook(({ path, key }) => useHistoryPage<string>(path, key), { initialProps: { path: "/history?scope=mine", key: "a" } });
    await waitFor(() => expect(result.current.items).toEqual(["old title"]));
    let finish: (page: unknown) => void = () => undefined;
    request.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    rerender({ path: "/history?scope=mine", key: "b" });
    await waitFor(() => expect(result.current.loading).toBe(true));
    expect(result.current.items).toEqual(["old title"]); // no blank flash while a better title is fetched
    await act(async () => { finish({ items: ["New title"], next_cursor: null, has_more: false }); });
    await waitFor(() => expect(result.current.items).toEqual(["New title"]));
    request.mockReturnValueOnce(new Promise(() => undefined));
    rerender({ path: "/history?scope=shared", key: "b" });
    await waitFor(() => expect(result.current.items).toEqual([]));
  });
});
