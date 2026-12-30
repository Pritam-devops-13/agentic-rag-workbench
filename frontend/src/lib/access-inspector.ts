/** Check access: what one person or group can do (GET /org/access/subject), the state of the screen as a query string (so a
 *  view can be shared), and the call that changes a direct workspace role. A collection has no role of its own (it follows
 *  its workspace), so nothing here builds a request for one. Pure: the server decides what anyone can do. */
import { roleLabel, type AccessMatrixSnapshot, type SubjectKind } from "@/lib/access-matrix";

export type InspectorSource = { kind: "direct" | "group" | "workspace" | "organization" | "open"; label: string | null; role: string | null };

type Entry = { role: string | null; direct_role: string | null; can: string[]; permissions: string[]; sources: InspectorSource[]; has_access: boolean };

/** A collection as information only: whoever reaches its workspace reaches it. There is nothing to grant on it. */
export type InspectorCollection = Entry & { id: string; name: string };
export type InspectorItem = Entry & {
  /** A workspace id, or "organization". */
  id: string;
  kind: "project" | "organization";
  name: string;
  collections: InspectorCollection[];
  collections_total: number;
};

export type InspectorPerson = { id: string; membership_id: string; name: string; email: string; org_role: string };

export type InspectorResult = {
  subject: { kind: SubjectKind; id: string; name: string; email: string | null; org_role: string | null };
  groups: Array<{ id: string; name: string }>;
  members: InspectorPerson[];
  summary: { workspaces_total: number; workspaces_with_access: number; collections_total: number; collections_with_access: number; groups: number };
  page: number;
  page_size: number;
  total: number;
  filtered: boolean;
  items: InspectorItem[];
};

// ---- Screen state in the address ------------------------------------------------------------------------------------

export const PAGE_SIZE = 10;
const ORGANIZATION = "organization";

export type Who = { kind: SubjectKind; id: string };
export type Tab = "overview" | "check";
export type ScreenState = {
  tab: Tab;
  /** The people and groups on show, in the order they were picked (at most MAX_WHO), one card each. */
  who: Who[];
  /** Workspace ids to narrow to; "organization" stands for what is organization-wide. */
  projects: string[];
  /** "selected" is the "Show everything, including no access" switch: it also lists the workspaces (all of them, or the chosen
   *  ones) and the collections the subject has no access to. */
  scope: "access" | "selected";
  q: string;
  page: number;
};

export const MAX_WHO = 5;

export const EMPTY_STATE: ScreenState = { tab: "overview", who: [], projects: [], scope: "access", q: "", page: 1 };

type Params = Pick<URLSearchParams, "get" | "getAll">;

export const whoKey = (who: Who): string => `${who.kind}:${who.id}`;

function parseWho(value: string | null): Who | null {
  const at = value ? value.indexOf(":") : -1;
  if (!value || at < 1) return null;
  const kind = value.slice(0, at);
  const id = value.slice(at + 1);
  return (kind === "person" || kind === "group") && id ? { kind, id } : null;
}

/** Whatever is in the address, made safe: anything unknown or malformed falls back to the default. Several `who` entries make
 *  several cards (repeats are dropped, at most MAX_WHO are kept); a link with one entry works as it always did. */
export function parseState(params: Params): ScreenState {
  const projects = [...new Set(params.getAll("project").filter(Boolean))];
  const page = Number.parseInt(params.get("page") ?? "", 10);
  const seen = new Set<string>();
  const who = params.getAll("who").map(parseWho).filter((found): found is Who => {
    if (!found || seen.has(whoKey(found))) return false;
    seen.add(whoKey(found));
    return true;
  }).slice(0, MAX_WHO);
  return {
    tab: params.get("tab") === "check" ? "check" : "overview",
    who,
    projects,
    scope: params.get("scope") === "selected" ? "selected" : "access",
    q: params.get("q") ?? "",
    page: Number.isFinite(page) && page > 0 ? page : 1
  };
}

/** The query string ("?a=b", or "" for the default view) for this state. */
export function encodeState(state: ScreenState): string {
  const params = new URLSearchParams();
  if (state.tab === "check") params.set("tab", "check");
  for (const who of state.who) params.append("who", whoKey(who));
  for (const project of state.projects) params.append("project", project);
  if (state.scope === "selected") params.set("scope", "selected");
  if (state.q.trim()) params.set("q", state.q);
  if (state.page > 1) params.set("page", String(state.page));
  const text = params.toString();
  return text ? `?${text}` : "";
}

/** Change the state. Changing who, the filter or the search goes back to page 1; only an explicit page keeps its number. */
export function withChange(state: ScreenState, change: Partial<ScreenState>): ScreenState {
  const next = { ...state, ...change };
  if (change.page === undefined) next.page = 1;
  return next;
}

/** The request for one subject under the state's filter and switch. With "show everything" and no workspace filter the request
 *  names every workspace (and the organization-wide part), because the server lists workspaces without access only by name. */
export function subjectPath(who: Who, state: Pick<ScreenState, "projects" | "scope" | "q">, allProjectIds: string[] = [], options: { page?: number; pageSize?: number; search?: boolean } = {}): string {
  const everything = state.scope === "selected";
  const projects = state.projects.length ? state.projects : everything ? [...allProjectIds, ORGANIZATION] : [];
  const params = new URLSearchParams({ kind: who.kind, id: who.id });
  for (const project of projects) params.append("project", project);
  params.set("scope", projects.length && everything ? "selected" : "access");
  if (options.search !== false && state.q.trim()) params.set("q", state.q.trim());
  params.set("page", String(options.page ?? 1));
  params.set("page_size", String(options.pageSize ?? PAGE_SIZE));
  return `/org/access/subject?${params.toString()}`;
}

/** The request for one subject of the state's list. */
export function inspectorPath(who: Who, state: ScreenState, allProjectIds: string[] = []): string {
  return subjectPath(who, state, allProjectIds, { page: state.page });
}

/** `who` with `added` appended when it is not there yet and there is room. */
export function addWho(list: Who[], added: Who): Who[] {
  return list.some((item) => whoKey(item) === whoKey(added)) || list.length >= MAX_WHO ? list : [...list, added];
}

/** The same request for another page. */
export function withPage(path: string, page: number): string {
  const [base, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  params.set("page", String(page));
  return `${base}?${params.toString()}`;
}

export const pageCount = (result: Pick<InspectorResult, "total" | "page_size">): number => Math.max(1, Math.ceil(result.total / (result.page_size || PAGE_SIZE)));

// ---- Words ------------------------------------------------------------------------------------------------------------

export function sourceText(source: InspectorSource): string {
  switch (source.kind) {
    case "direct": return "direct";
    case "group": return source.label ? `via group ${source.label}` : "via a group";
    case "workspace": return source.label ? `via workspace ${source.label}` : "via the workspace";
    case "organization": return "organization role";
    case "open": return "not in a workspace (legacy)";
  }
}

export const sourcesText = (sources: InspectorSource[]): string => sources.map(sourceText).join(" · ");

/** A source as the end of "Granted through ...". */
function throughText(source: InspectorSource): string {
  switch (source.kind) {
    case "direct": return "a direct role";
    case "group": return source.label ? `group ${source.label}` : "a group";
    case "workspace": return source.label ? `workspace ${source.label}` : "the workspace";
    case "organization": return "the organization role";
    case "open": return "a folder that is not in a workspace (legacy)";
  }
}

/** The sources that are not a direct grant, for "Granted through ..."; empty when there are none. */
export const indirectText = (sources: InspectorSource[]): string => sources.filter((source) => source.kind !== "direct").map(throughText).join(", ");

export const canText = (can: string[]): string => (can.length ? `Can ${can.join(", ")}` : "Cannot open");

// ---- The short wording of a card ------------------------------------------------------------------------------------------

/** Where a workspace's access comes from, in a few words: "direct", "via Finance", "via admin role", joined with " · ". */
export function shortSources(sources: InspectorSource[]): string {
  const parts = sources.map((source) => {
    switch (source.kind) {
      case "direct": return "direct";
      case "group": return source.label ? `via ${source.label}` : "via a group";
      case "workspace": return "via the workspace";
      case "organization": return source.role ? `via ${source.role} role` : "via organization role";
      case "open": return "outside any workspace";
    }
  });
  return [...new Set(parts)].join(" · ");
}

/** A collection says nothing new when the person has access to it and all of that access runs through the workspace or the
 *  organization role: it is then shown as a name only. Anything else (no access, a direct or group grant) is worth a note. */
export function collectionDiffers(collection: InspectorCollection, workspace: Pick<InspectorItem, "has_access">): boolean {
  if (collection.has_access !== workspace.has_access) return true;
  if (!collection.has_access) return false;
  return !collection.sources.every((source) => source.kind === "workspace" || source.kind === "organization");
}

/** The one line a collapsed workspace shows for its collections. */
export function collectionsSummary(item: Pick<InspectorItem, "has_access" | "collections_total">, shown: InspectorCollection[]): string {
  const total = Math.max(item.collections_total, shown.length);
  if (total === 0) return "No folders here.";
  const noun = plural(total, "folder", "folders");
  const differing = shown.filter((collection) => collectionDiffers(collection, item)).length;
  if (!item.has_access && shown.every((collection) => !collection.has_access)) return `${noun}, none reached`;
  if (differing > 0) return `${noun}: ${differing} differ${differing === 1 ? "s" : ""} from the workspace`;
  return `${noun}, access through the workspace`;
}

/** The organization-wide part has something to show only with a real organization role; a legacy collection alone becomes a note. */
export function organizationCardVisible(item: InspectorItem): boolean {
  return item.kind !== "organization" || item.role !== null;
}

/** "1 legacy collection outside any workspace", or null when there is none. */
export function legacyNote(items: InspectorItem[]): string | null {
  const count = items.filter((item) => item.kind === "organization" && !organizationCardVisible(item)).reduce((sum, item) => sum + Math.max(item.collections_total, item.collections.length), 0);
  return count ? `${plural(count, "legacy folder", "legacy folders")} outside any workspace` : null;
}

// ---- Changing a direct workspace role -----------------------------------------------------------------------------------

export type GrantRequest = { method: "POST" | "DELETE"; path: string; body?: Record<string, string> };

/** The call that makes `role` the subject's DIRECT role on the workspace (null: take it away). Only a workspace has roles to
 *  give; asking for anything else is a mistake in the caller and throws instead of building a request. */
export function grantRequest(subject: Who, resource: { kind: "project"; id: string }, role: string | null): GrantRequest {
  if ((resource.kind as string) !== "project") throw new Error("Only a workspace has roles to change.");
  const path = `/projects/${encodeURIComponent(resource.id)}/${subject.kind === "person" ? "members" : "groups"}`;
  if (role === null) return { method: "DELETE", path: `${path}/${encodeURIComponent(subject.id)}` };
  return { method: "POST", path, body: { [subject.kind === "person" ? "user_id" : "group_id"]: subject.id, role } };
}


// ---- The result in plain language -----------------------------------------------------------------------------------------

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** One sentence that says how far the person or group reaches, with the counts folded in. */
export function reachSentence(result: Pick<InspectorResult, "subject" | "summary">): string {
  const { subject, summary } = result;
  const who = subject.kind === "group" ? `${subject.name} (group)` : subject.org_role ? `${subject.name} (${subject.org_role})` : subject.name;
  if (!summary.workspaces_with_access) return `${who} has no access to any workspace.`;
  const collections = summary.collections_with_access ? ` and ${plural(summary.collections_with_access, "folder", "folders")}` : "";
  const verb = subject.kind === "group" ? "gives access to" : "can reach";
  return `${who} ${verb} ${summary.workspaces_with_access} of ${plural(summary.workspaces_total, "workspace", "workspaces")}${collections}.`;
}

/** A group a person is in, with the workspace roles the group itself holds (direct grants in the snapshot). */
export type GroupRoles = { id: string; name: string; roles: Array<{ workspace: string; role: string }> };

export function groupRoles(snapshot: AccessMatrixSnapshot, groups: Array<{ id: string; name: string }>): GroupRoles[] {
  const names = new Map(snapshot.projects.map((project) => [project.id, project.name]));
  return groups.map((group) => ({
    id: group.id,
    name: group.name,
    roles: snapshot.grants
      .filter((grant) => grant.subject.kind === "group" && grant.subject.id === group.id && grant.resource.kind === "project")
      .map((grant) => ({ workspace: names.get(grant.resource.id) ?? grant.resource.id, role: roleLabel(snapshot, "project", grant.role) }))
  }));
}

/** What a group gives, for the line beside its name: "no role on any workspace" or "Member on Legal, Viewer on Sales". */
export const groupRolesText = (group: GroupRoles): string => (group.roles.length ? group.roles.map((item) => `${item.role} on ${item.workspace}`).join(", ") : "no role on any workspace");
