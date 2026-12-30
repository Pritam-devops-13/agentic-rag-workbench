import { describe, expect, it } from "vitest";

import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import type { RegistryAgent } from "@/lib/types";

import { agentCounts, canDeleteCollection, canRenameCollection, collectionsOf, descriptionProblem, filterWorkspaces, isWatched, memberName, nameProblem, roleLabel } from "./workspaces-admin";

const space = (id: string, name: string, over: Partial<Workspace> = {}): Workspace => ({ id, name, description: "", collection_count: 0, ...over });
const collection = (id: string, name: string, over: Partial<Collection> = {}): Collection => ({ id, name, project_id: "p1", document_count: 0, ...over });
const agent = (name: string, project_id: string | null): RegistryAgent => ({ name, description: "x", version: 1, handoff_mode: "none", handoffs: [], tools: [], model: null, source: "organization", model_id: null, project_id });

describe("nameProblem and descriptionProblem", () => {
  it("asks for a name, and refuses one longer than 80 characters", () => {
    expect(nameProblem("   ")).toBe("Give the workspace a name.");
    expect(nameProblem("Finance")).toBeNull();
    expect(nameProblem("x".repeat(81))).toMatch(/at most 80/);
    expect(nameProblem("x".repeat(80))).toBeNull();
  });

  it("refuses a description longer than 500 characters", () => {
    expect(descriptionProblem("")).toBeNull();
    expect(descriptionProblem("y".repeat(501))).toMatch(/at most 500/);
  });
});

describe("filterWorkspaces", () => {
  const all = [space("1", "Finance", { description: "Budgets and payroll" }), space("2", "Legal")];
  it("matches name or description, ignoring case, and keeps all for an empty search", () => {
    expect(filterWorkspaces(all, "")).toHaveLength(2);
    expect(filterWorkspaces(all, "fin").map((item) => item.id)).toEqual(["1"]);
    expect(filterWorkspaces(all, "PAYROLL").map((item) => item.id)).toEqual(["1"]);
    expect(filterWorkspaces(all, "none")).toEqual([]);
  });
});

describe("counts and lines", () => {
  it("counts agents per workspace and ignores agents without one", () => {
    expect([...agentCounts([agent("a", "p1"), agent("b", "p1"), agent("c", "p2"), agent("d", null)])]).toEqual([["p1", 2], ["p2", 1]]);
  });
});

describe("collection rules", () => {
  const ws = space("p1", "Finance", { watch_collection_id: "w" });
  it("lists the workspace's collections by name", () => {
    expect(collectionsOf([collection("b", "Beta"), collection("a", "Alpha"), collection("o", "Other", { project_id: "p2" })], "p1").map((item) => item.name)).toEqual(["Alpha", "Beta"]);
  });

  it("never renames or deletes the watched collection, and deletes only an empty one", () => {
    const watched = collection("w", "Watched files - Finance");
    expect(isWatched(ws, watched)).toBe(true);
    expect(canRenameCollection(ws, watched)).toBe(false);
    expect(canDeleteCollection(ws, watched)).toBe(false);
    expect(canRenameCollection(ws, collection("c", "Docs", { document_count: 4 }))).toBe(true);
    expect(canDeleteCollection(ws, collection("c", "Docs", { document_count: 4 }))).toBe(false);
    expect(canDeleteCollection(ws, collection("c", "Docs"))).toBe(true);
  });
});

describe("people", () => {
  it("names a person by name, then e-mail, then id, and labels roles", () => {
    expect(memberName({ user_id: "u", name: "Bob", email: "b@x.io", role: "member" })).toBe("Bob");
    expect(memberName({ user_id: "u", name: null, email: "b@x.io", role: "member" })).toBe("b@x.io");
    expect(memberName({ user_id: "u", role: "member" })).toBe("u");
    expect(roleLabel("owner")).toBe("Owner");
    expect(roleLabel("member")).toBe("Member");
  });
});

describe("addCandidates", () => {
  const people = [
    { user_id: "a", name: "Ana Lee", email: "ana@x.io", role: "member" },
    { user_id: "b", name: "Bob Roy", email: "bob@work.io", role: "member" },
    { user_id: "c", name: "", email: "cy@x.io", role: null }
  ];
  it("leaves out people who already hold a direct role, and sorts by name", async () => {
    const { addCandidates } = await import("./workspaces-admin");
    expect(addCandidates(people, [{ user_id: "a", role: "member" }], "").map((p) => p.user_id)).toEqual(["b", "c"]);
  });
  it("searches name and e-mail without regard to case", async () => {
    const { addCandidates } = await import("./workspaces-admin");
    expect(addCandidates(people, [], "WORK.io").map((p) => p.user_id)).toEqual(["b"]);
    expect(addCandidates(people, [], "ana").map((p) => p.user_id)).toEqual(["a"]);
  });
});
