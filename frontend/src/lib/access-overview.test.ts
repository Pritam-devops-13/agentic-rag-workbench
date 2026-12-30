import { describe, expect, it } from "vitest";

import type { AccessMatrixSnapshot } from "@/lib/access-matrix";
import { SNAPSHOT } from "@/lib/access-matrix-fixture";

import { COMPACT_ABOVE, ORGANIZATION_ID, buildOverview, isCompact, tableRows, type OverviewBox } from "./access-overview";

const box = (id: string) => buildOverview(SNAPSHOT).boxes.find((item) => item.id === id)!;

describe("buildOverview", () => {
  it("counts the organization, and puts the organization-wide box first and then one box per workspace", () => {
    const overview = buildOverview(SNAPSHOT);
    expect(overview).toMatchObject({ people: 4, groups: 2, workspaces: 2 });
    expect(overview.boxes.map((item) => item.id)).toEqual([ORGANIZATION_ID, "p1", "p2"]);
    expect(overview.boxes[0]).toMatchObject({ kind: "organization", name: "Organization-wide" });
  });

  it("counts people with a direct grant plus the members of groups holding one, once each", () => {
    // Finance: direct ada, cara, dan; groups fin (ada, bob, dan) and ops (cara) -> ada, cara, dan, bob
    expect(box("p1")).toMatchObject({ people: 4, groups: 2 });
  });

  it("counts as 'via groups' only the people with no direct grant", () => {
    expect(box("p1").viaGroups).toBe(1); // bob
    // Engineering: nothing direct; ops (cara) holds a role
    expect(box("p2")).toMatchObject({ people: 1, viaGroups: 1, groups: 1 });
  });

  it("counts collections by workspace, and the legacy ones that are not in a workspace (General included) in the organization-wide box", () => {
    expect(box("p1").collections).toBe(1);
    expect(box("p2").collections).toBe(1);
    expect(box(ORGANIZATION_ID).collections).toBe(2); // Board papers, General
  });

  it("counts a person once when they are in two groups that hold a role", () => {
    const snapshot: AccessMatrixSnapshot = {
      ...SNAPSHOT,
      grants: [
        { subject: { kind: "group", id: "fin" }, resource: { kind: "project", id: "p1" }, role: "viewer" },
        { subject: { kind: "group", id: "ops" }, resource: { kind: "project", id: "p1" }, role: "viewer" }
      ],
      memberships: [{ person_id: "ada", group_id: "fin" }, { person_id: "ada", group_id: "ops" }]
    };
    expect(buildOverview(snapshot).boxes.find((item) => item.id === "p1")).toMatchObject({ people: 1, viaGroups: 1, groups: 2 });
  });

  it("has nothing to count in an empty organization", () => {
    const overview = buildOverview({ ...SNAPSHOT, people: [], groups: [], projects: [], collections: [], grants: [], memberships: [] });
    expect(overview.boxes).toHaveLength(1);
    expect(overview.boxes[0].collections).toBe(0);
  });
});

describe("isCompact", () => {
  const many = (count: number) => buildOverview({ ...SNAPSHOT, projects: Array.from({ length: count }, (_, n) => ({ id: `w${n}`, name: `W${n}` })) });
  it("switches to a table only above twelve workspaces", () => {
    expect(COMPACT_ABOVE).toBe(12);
    expect(isCompact(many(12))).toBe(false);
    expect(isCompact(many(13))).toBe(true);
  });
});

describe("tableRows", () => {
  const boxes: OverviewBox[] = [
    { id: "organization", name: "Organization-wide", kind: "organization", people: 0, viaGroups: 0, groups: 0, collections: 9 },
    { id: "a", name: "Alpha", kind: "project", people: 2, viaGroups: 0, groups: 1, collections: 5 },
    { id: "b", name: "Beta", kind: "project", people: 7, viaGroups: 3, groups: 2, collections: 1 },
    { id: "c", name: "Gamma", kind: "project", people: 7, viaGroups: 0, groups: 0, collections: 3 }
  ];
  const names = (rows: OverviewBox[]) => rows.map((row) => row.name);

  it("sorts by name, either way, keeping the organization-wide row on top", () => {
    expect(names(tableRows(boxes, "", { key: "name", descending: false }))).toEqual(["Organization-wide", "Alpha", "Beta", "Gamma"]);
    expect(names(tableRows(boxes, "", { key: "name", descending: true }))).toEqual(["Organization-wide", "Gamma", "Beta", "Alpha"]);
  });

  it("sorts by people or collections, breaking ties by name", () => {
    expect(names(tableRows(boxes, "", { key: "people", descending: true }))).toEqual(["Organization-wide", "Beta", "Gamma", "Alpha"]);
    expect(names(tableRows(boxes, "", { key: "collections", descending: false }))).toEqual(["Organization-wide", "Beta", "Gamma", "Alpha"]);
  });

  it("narrows by name, ignoring case", () => {
    expect(names(tableRows(boxes, " ALP ", { key: "name", descending: false }))).toEqual(["Alpha"]);
    expect(tableRows(boxes, "zzz", { key: "name", descending: false })).toEqual([]);
  });
});
