import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

/** The id of the box (and of the filter) for collections that sit directly under the organization. */
export const ORGANIZATION_ID = "organization";

/** More workspaces than this and the boxes give way to a table that can be searched and sorted. */
export const COMPACT_ABOVE = 12;

export type OverviewBox = {
  id: string;
  name: string;
  kind: "project" | "organization";
  /** Everyone with access to the workspace: a direct grant, or membership of a group that holds a grant. */
  people: number;
  /** Of those, the ones with no direct grant: they get it only through a group. */
  viaGroups: number;
  /** Groups holding a role on the workspace. */
  groups: number;
  collections: number;
};

export type Overview = { people: number; groups: number; workspaces: number; boxes: OverviewBox[] };

/** One box per workspace, and first the box for what is organization-wide. Counts come from the direct grants and memberships
 *  in the snapshot; the people of the organization-wide box are not counted (it has no role of its own). */
export function buildOverview(snapshot: AccessMatrixSnapshot): Overview {
  const membersOf = new Map<string, string[]>();
  for (const link of snapshot.memberships) membersOf.set(link.group_id, [...(membersOf.get(link.group_id) ?? []), link.person_id]);

  const boxes: OverviewBox[] = [{
    id: ORGANIZATION_ID,
    name: "Organization-wide",
    kind: "organization",
    people: 0,
    viaGroups: 0,
    groups: 0,
    collections: snapshot.collections.filter((collection) => collection.project_id === null).length
  }];
  for (const project of snapshot.projects) {
    const direct = new Set<string>();
    const holders = new Set<string>();
    for (const grant of snapshot.grants) {
      if (grant.resource.kind !== "project" || grant.resource.id !== project.id) continue;
      if (grant.subject.kind === "person") direct.add(grant.subject.id);
      else holders.add(grant.subject.id);
    }
    const through = new Set<string>();
    for (const groupId of holders) for (const personId of membersOf.get(groupId) ?? []) if (!direct.has(personId)) through.add(personId);
    boxes.push({
      id: project.id,
      name: project.name,
      kind: "project",
      people: direct.size + through.size,
      viaGroups: through.size,
      groups: holders.size,
      collections: snapshot.collections.filter((collection) => collection.project_id === project.id).length
    });
  }
  return { people: snapshot.people.length, groups: snapshot.groups.length, workspaces: snapshot.projects.length, boxes };
}

export const isCompact = (overview: Overview): boolean => overview.workspaces > COMPACT_ABOVE;

export type SortKey = "name" | "people" | "collections";
export type Sort = { key: SortKey; descending: boolean };

/** The table's rows: narrowed by name, then sorted. The organization-wide row always stays on top. */
export function tableRows(boxes: OverviewBox[], query: string, sort: Sort): OverviewBox[] {
  const needle = query.trim().toLowerCase();
  const kept = needle ? boxes.filter((box) => box.name.toLowerCase().includes(needle)) : boxes;
  const top = kept.filter((box) => box.kind === "organization");
  const rest = kept.filter((box) => box.kind !== "organization");
  const sign = sort.descending ? -1 : 1;
  rest.sort((a, b) => sign * (sort.key === "name" ? a.name.localeCompare(b.name) : a[sort.key] - b[sort.key]) || a.name.localeCompare(b.name));
  return [...top, ...rest];
}
