import { describe, expect, it } from "vitest";

import { SNAPSHOT } from "@/lib/access-matrix-fixture";
import { isWaiting, workspaceColumn, workspacesByPerson } from "@/lib/people-workspaces";

const text = (id: string) => (workspacesByPerson(SNAPSHOT).get(id) ?? []).map((w) => `${w.name}:${w.role}${w.via ? `@${w.via}` : ""}`);

describe("workspacesByPerson", () => {
  it("gives a person their own role", () => {
    expect(text("ada")).toEqual(["Finance:editor"]);
  });

  it("gives a person the role a group they belong to holds, and says which group", () => {
    expect(text("bob")).toEqual(["Finance:viewer@Finance team"]);
  });

  it("keeps the stronger role when a person reaches a workspace twice, and sorts by workspace name", () => {
    expect(text("cara")).toEqual(["Engineering:editor@Operations", "Finance:owner@Operations"]);
  });

  it("keeps their own role when a group gives the same one", () => {
    expect(text("dan")).toEqual(["Finance:viewer"]);
  });

  it("has nothing for someone with no role anywhere", () => {
    const nobody = { ...SNAPSHOT, people: [...SNAPSHOT.people, { id: "eve", membership_id: "om_eve", name: "Eve", email: "eve@example.com", org_role: "member" }] };
    expect(workspacesByPerson(nobody).get("eve")).toBeUndefined();
  });

  it("uses the words the server gives for a role", () => {
    expect(workspacesByPerson(SNAPSHOT).get("ada")?.[0].roleLabel).toBe("Editor");
  });
});

describe("isWaiting", () => {
  const nobody = { ...SNAPSHOT, people: [...SNAPSHOT.people, { id: "eve", membership_id: "om_eve", name: "Eve", email: "eve@example.com", org_role: "member" }] };
  const column = workspaceColumn(nobody);

  it("is true for a member in no workspace", () => {
    expect(isWaiting({ user_id: "eve", role: "member" }, column)).toBe(true);
  });

  it("is false for a member in a workspace, directly or through a group", () => {
    expect(isWaiting({ user_id: "dan", role: "member" }, column)).toBe(false);
    expect(isWaiting({ user_id: "bob", role: "member" }, column)).toBe(false);
  });

  it("is false for an administrator, who reads everything", () => {
    expect(isWaiting({ user_id: "eve", role: "admin" }, column)).toBe(false);
  });

  it("is not judged for someone the snapshot did not reach, nor while it has not loaded", () => {
    expect(isWaiting({ user_id: "zed", role: "member" }, column)).toBe(false);
    expect(isWaiting({ user_id: "eve", role: "member" }, { state: "loading" })).toBe(false);
  });
});
