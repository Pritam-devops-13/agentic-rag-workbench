import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { AccessModel, OrgMember } from "@/lib/types";

import { useOrgAccess } from "./use-org-access";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const BOB: OrgMember = { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "member" };
const ROOT: OrgMember = { user_id: "root", name: "Root Admin", email: "root@example.com", role: "admin" };
const MODEL: AccessModel = { resource_types: [], roles: [], shared_conversations: 1 };

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/org/members") return [ROOT, BOB];
    if (path === "/org/model") return MODEL;
    return undefined;
  });
}

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("useOrgAccess", () => {
  it("loads the people and the model together", async () => {
    serve();
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.people.map((p) => p.user_id)).toEqual(["root", "bob"]);
    expect(result.current.model).toEqual(MODEL);
    expect(result.current.error).toBeNull();
  });

  it("still shows the people when only the model fails, and says so", async () => {
    serve((path) => (path === "/org/model" ? new ApiError("The access model needs WorkOS.", 503) : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.people).toHaveLength(2);
    expect(result.current.model).toBeNull();
    expect(result.current.modelError).toBe("The access model needs WorkOS.");
    expect(result.current.error).toBeNull();
  });

  it("reports a failed people list and shows nobody", async () => {
    serve((path) => (path === "/org/members" ? new ApiError("The list of people is temporarily unavailable.", 503) : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.people).toEqual([]);
    expect(result.current.error).toBe("The list of people is temporarily unavailable.");
  });

  it("changes a role with a PATCH, updates the row from the answer and warns about the session", async () => {
    serve((path, init) => (init?.method === "PATCH" ? { ...BOB, role: "admin" } : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => result.current.changeRole(BOB, "admin"));

    const call = apiRequest.mock.calls.find(([, init]) => init?.method === "PATCH");
    expect(call?.[0]).toBe("/org/members/bob");
    expect(JSON.parse(call?.[1].body)).toEqual({ role: "admin" });
    expect(result.current.people.find((p) => p.user_id === "bob")?.role).toBe("admin");
    expect(result.current.notice?.tone).toBe("success");
    expect(result.current.notice?.text).toContain("five minutes");
    expect(result.current.busy).toBeNull();
  });

  it("keeps the old role and shows the server's reason when a change is refused", async () => {
    serve((path, init) => (init?.method === "PATCH" ? new ApiError("The organization must keep at least one administrator.", 409) : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => result.current.changeRole(ROOT, "member"));

    expect(result.current.people.find((p) => p.user_id === "root")?.role).toBe("admin");
    expect(result.current.notice).toEqual({ tone: "error", text: "The organization must keep at least one administrator." });
  });

  it("removes a person with a DELETE and drops the row", async () => {
    serve();
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => result.current.remove(BOB));

    expect(apiRequest).toHaveBeenCalledWith("/org/members/bob", { method: "DELETE" });
    expect(result.current.people.map((p) => p.user_id)).toEqual(["root"]);
    expect(result.current.notice?.text).toContain("Bob Roy was removed");
  });

  it("keeps the row when the removal fails", async () => {
    serve((path, init) => (init?.method === "DELETE" ? new ApiError("Try again.", 503) : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => result.current.remove(BOB));

    expect(result.current.people).toHaveLength(2);
    expect(result.current.notice).toEqual({ tone: "error", text: "Try again." });
  });

  it("marks the person it is working on while the call is out", async () => {
    let finish: () => void = () => undefined;
    serve((path, init) => (init?.method === "PATCH" ? new Promise<OrgMember>((done) => { finish = () => done({ ...BOB, role: "admin" }); }) : undefined));
    const { result } = renderHook(() => useOrgAccess());
    await waitFor(() => expect(result.current.loading).toBe(false));

    let pending: Promise<boolean> = Promise.resolve(false);
    act(() => {
      pending = result.current.changeRole(BOB, "admin");
    });
    await waitFor(() => expect(result.current.busy).toBe("bob"));
    await act(async () => {
      finish();
      await pending;
    });
    expect(result.current.busy).toBeNull();
  });
});
