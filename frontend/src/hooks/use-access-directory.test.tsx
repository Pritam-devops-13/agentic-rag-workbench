import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAccessDirectory } from "./use-access-directory";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const MEMBERS = [{ user_id: "u1", name: "Ada Lovelace", email: "ada@x.io", role: "admin" }, { user_id: "u2", name: "", email: "bob@x.io", role: "member" }];
const GROUPS = [{ id: "group_1", name: "Finance team", description: "" }];

beforeEach(() => { apiRequest.mockReset(); });

describe("useAccessDirectory", () => {
  it("reads the member list and the group list in parallel, with the ids the subject request uses", async () => {
    apiRequest.mockImplementation(async (path: string) => (path === "/org/members" ? MEMBERS : GROUPS));
    const { result } = renderHook(() => useAccessDirectory());
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.people).toEqual([{ id: "u1", name: "Ada Lovelace", email: "ada@x.io" }, { id: "u2", name: "", email: "bob@x.io" }]);
    expect(result.current.groups).toEqual([{ id: "group_1", name: "Finance team" }]);
    expect(result.current.error).toBeNull();
    expect(apiRequest).toHaveBeenCalledTimes(2);
  });

  it("keeps the other list when one fails, and says which", async () => {
    apiRequest.mockImplementation(async (path: string) => { if (path === "/org/groups") throw new Error("groups down"); return MEMBERS; });
    const { result } = renderHook(() => useAccessDirectory());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.people).toHaveLength(2);
    expect(result.current.groups).toEqual([]);
    expect(result.current.error).toMatch(/groups could not be loaded/);
  });

  it("asks only once", async () => {
    apiRequest.mockImplementation(async (path: string) => (path === "/org/members" ? MEMBERS : GROUPS));
    const { result, rerender } = renderHook(() => useAccessDirectory());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => { rerender(); });
    expect(apiRequest).toHaveBeenCalledTimes(2);
  });
});
