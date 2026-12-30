import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { OrgGroupOverview, OrgMember } from "@/lib/types";

import { useOrgGroups } from "./use-org-groups";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const FIN: OrgGroupOverview = { id: "group_fin", name: "Finance", description: "", member_ids: ["bob"] };
const BOB: OrgMember = { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "member" };
const CARA: OrgMember = { user_id: "cara", name: "Cara Lee", email: "cara@example.com", role: "member" };

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/org/groups/overview") return [FIN];
    return undefined;
  });
}

async function ready() {
  const hook = renderHook(() => useOrgGroups());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("useOrgGroups", () => {
  it("loads the groups with their members", async () => {
    serve();
    const { result } = await ready();
    expect(result.current.groups).toEqual([FIN]);
    expect(result.current.error).toBeNull();
  });

  it("shows the reason and no groups when they cannot be loaded", async () => {
    serve(() => new ApiError("Groups need WorkOS authentication.", 503));
    const { result } = await ready();
    expect(result.current.groups).toEqual([]);
    expect(result.current.error).toBe("Groups need WorkOS authentication.");
  });

  it("creates a group with a POST and keeps the list sorted by name", async () => {
    serve((path, init) => (init?.method === "POST" ? { id: "group_acc", name: "Accounts", description: "" } : undefined));
    const { result } = await ready();
    await act(async () => void (await result.current.create("Accounts", "")));
    expect(JSON.parse(apiRequest.mock.calls.find(([, init]) => init?.method === "POST")?.[1].body)).toEqual({ name: "Accounts", description: "" });
    expect(result.current.groups.map((g) => g.name)).toEqual(["Accounts", "Finance"]);
    expect(result.current.groups[0].member_ids).toEqual([]);
  });

  it("renames, and deletes with a DELETE", async () => {
    serve((path, init) => (init?.method === "PATCH" ? { id: "group_fin", name: "Accounts", description: "" } : undefined));
    const { result } = await ready();
    await act(async () => void (await result.current.rename(FIN, "Accounts")));
    expect(result.current.groups[0].name).toBe("Accounts");
    await act(async () => void (await result.current.remove(FIN)));
    expect(apiRequest).toHaveBeenCalledWith("/org/groups/group_fin", { method: "DELETE" });
    expect(result.current.groups).toEqual([]);
    expect(result.current.notice?.text).toContain("no longer open");
  });

  it("adds a member with a PUT once, and removes with a DELETE", async () => {
    serve();
    const { result } = await ready();
    await act(async () => void (await result.current.addMember(FIN, CARA)));
    await act(async () => void (await result.current.addMember(FIN, CARA)));
    expect(apiRequest).toHaveBeenCalledWith("/org/groups/group_fin/members/cara", { method: "PUT" });
    expect(result.current.groups[0].member_ids).toEqual(["bob", "cara"]);

    await act(async () => void (await result.current.removeMember(FIN, BOB)));
    expect(apiRequest).toHaveBeenCalledWith("/org/groups/group_fin/members/bob", { method: "DELETE" });
    expect(result.current.groups[0].member_ids).toEqual(["cara"]);
  });

  it("keeps the list and shows the server's reason when a change fails", async () => {
    serve((path, init) => (init?.method === "PUT" ? new ApiError("That person is not an active member of your organization.", 422) : undefined));
    const { result } = await ready();
    let worked: boolean | undefined;
    await act(async () => {
      worked = await result.current.addMember(FIN, CARA);
    });
    expect(worked).toBe(false);
    expect(result.current.groups[0].member_ids).toEqual(["bob"]);
    expect(result.current.notice).toEqual({ tone: "error", text: "That person is not an active member of your organization." });
    expect(result.current.busy).toBeNull();
  });

  it("reports whether an action worked, so a form can stay open when it did not", async () => {
    serve((path, init) => (init?.method === "POST" ? new ApiError("A group with that name already exists.", 409) : undefined));
    const { result } = await ready();
    let worked = true;
    await act(async () => {
      worked = await result.current.create("Finance", "");
    });
    expect(worked).toBe(false);
  });
});
