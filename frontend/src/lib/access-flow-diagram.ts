/** The Overview "Organizations, workspaces and access" diagram: dummy data that tells the story in plain words.
 *
 *  It follows the reference hierarchy: an Organization has two children, Personal chats and a Workspace, and a workspace
 *  contains agents, collections and channels. Two tabs draw the same organization with two different workspaces, and the
 *  same four people hold different roles in each, so one person can be shown with different access. Nothing here comes from
 *  the API. Positions are SVG user units. */

import type { GroupId } from "@/lib/architecture-diagram";

export type TabId = "a" | "b";
export type FlowGroup = GroupId | "chat";
export type FlowKind = "org" | "workspace" | "agent" | "collection" | "channel" | "conversation" | "chat" | "person" | "group";

export const TABS: { id: TabId; label: string; sub: string }[] = [
  { id: "a", label: "Workspace A", sub: "Finance" },
  { id: "b", label: "Workspace B", sub: "Legal" }
];
const tabLabel = (tab: TabId): string => TABS.find((item) => item.id === tab)?.label ?? "";
const tabName = (tab: TabId): string => { const item = TABS.find((entry) => entry.id === tab); return item ? `${item.label} (${item.sub})` : ""; };

/** Each kind borrows the tint of one architecture-diagram group (personal chats get their own teal), so the diagrams look like one family. */
export const KINDS: { id: FlowKind; label: string; group: FlowGroup }[] = [
  { id: "org", label: "Organization", group: "application" },
  { id: "workspace", label: "Workspace", group: "edge" },
  { id: "agent", label: "Agents", group: "ai" },
  { id: "collection", label: "Folders", group: "data" },
  { id: "channel", label: "Channels", group: "async" },
  { id: "conversation", label: "Personal chats", group: "chat" },
  { id: "person", label: "People", group: "identity" },
  { id: "group", label: "Groups", group: "observability" }
];

export const groupOfKind = (kind: FlowKind): FlowGroup => (kind === "chat" ? "chat" : KINDS.find((item) => item.id === kind)?.group ?? "application");

export type FlowNode = {
  id: string;
  kind: FlowKind;
  label: string;
  sub: string;
  x: number;
  y: number;
  w: number;
  h: number;
  /** What it is, in plain words (the info panel). A person's "can see" part is added from the data. */
  description: string;
  /** A person drawn inside the box of the group they belong to. */
  member?: string;
  /** A chat that belongs to one person, and the people it is shared with. */
  owner?: string;
  sharedWith?: string[];
};

export const VIEW_W = 1340;
export const VIEW_H = 630;

const CHILD_W = 190;
const CHILD_H = 60;
const CHAT_W = 170;

const COMMON: FlowNode[] = [
  { id: "org", kind: "org", label: "Acme Corp", sub: "Organization", x: 575, y: 44, w: 240, h: 60,
    description: "The company account. Everything below it, the workspaces and the personal chats, belongs to this one organization. Administrators manage all of it." },
  { id: "chats", kind: "conversation", label: "Personal chats", sub: "Private per person", x: 790, y: 190, w: 220, h: 64,
    description: "Everyone's own chats with the assistants. Each chat belongs to one person and is private to them, unless they share it. Administrators can read chats, and every reading is logged." },
  { id: "pritam-chats", kind: "chat", label: "Pritam's chats", sub: "Only Pritam", x: 830, y: 300, w: CHAT_W, h: CHILD_H, owner: "pritam",
    description: "Pritam's own chats. Only Pritam can open them." },
  { id: "sam-chats", kind: "chat", label: "Sam's chats", sub: "Only Sam", x: 830, y: 376, w: CHAT_W, h: CHILD_H, owner: "sam",
    description: "Sam's own chats. Only Sam can open them." },
  { id: "lee-chats", kind: "chat", label: "Lee's chats", sub: "Only Lee", x: 830, y: 452, w: CHAT_W, h: CHILD_H, owner: "lee",
    description: "Lee's own chats. Only Lee can open them." },
  { id: "shared-chat", kind: "chat", label: "Shared chat", sub: "Sam can view", x: 830, y: 528, w: CHAT_W, h: CHILD_H, owner: "pritam", sharedWith: ["sam"],
    description: "A chat Pritam chose to share with Sam. Sam has the Viewer role on it, so Sam can read it but not change it." },

  { id: "alex", kind: "person", label: "Alex", sub: "Manages everything", x: 1090, y: 44, w: 210, h: 60,
    description: "Alex is an Administrator of Acme Corp." },
  { id: "finance-team", kind: "group", label: "Finance team", sub: "Pritam and Sam", x: 20, y: 210, w: 200, h: 200,
    description: "A group of people. Giving the group a role on a workspace gives that role to everyone in it, so nobody has to be added one by one." },
  { id: "pritam", kind: "person", label: "Pritam", sub: "Finance team", x: 36, y: 270, w: 168, h: 60, member: "finance-team",
    description: "Pritam is in the Finance team." },
  { id: "sam", kind: "person", label: "Sam", sub: "Finance team", x: 36, y: 340, w: 168, h: 60, member: "finance-team",
    description: "Sam is in the Finance team." },
  { id: "lee", kind: "person", label: "Lee", sub: "Not in a group", x: 20, y: 440, w: 200, h: 60,
    description: "Lee is not in any group, so Lee only has the roles given directly." }
];

const WORKSPACE_NODES: Record<TabId, FlowNode[]> = {
  a: [
    { id: "ws", kind: "workspace", label: "Workspace A", sub: "Finance", x: 380, y: 190, w: 220, h: 64,
      description: "A workspace is where a team works. Its agents, folders and channels live inside it. Access is given to the workspace, and everything inside it follows." },
    { id: "ws-1", kind: "agent", label: "Ledger agent", sub: "Agent", x: 410, y: 300, w: CHILD_W, h: CHILD_H, description: "An assistant built for Workspace A. Only people with a role on it can use it." },
    { id: "ws-2", kind: "agent", label: "Forecast agent", sub: "Agent", x: 410, y: 376, w: CHILD_W, h: CHILD_H, description: "An assistant built for Workspace A. Only people with a role on it can use it." },
    { id: "ws-3", kind: "collection", label: "Invoices", sub: "Folder", x: 410, y: 452, w: CHILD_W, h: CHILD_H, description: "A set of documents in Workspace A. People with a role on it can read it and add documents." },
    { id: "ws-4", kind: "channel", label: "Budget talk", sub: "Channel", x: 410, y: 528, w: CHILD_W, h: CHILD_H, description: "A shared chat in Workspace A. Everyone with a role on it can join in." }
  ],
  b: [
    { id: "ws", kind: "workspace", label: "Workspace B", sub: "Legal", x: 380, y: 190, w: 220, h: 64,
      description: "A workspace is where a team works. Its agents, folders and channels live inside it. Access is given to the workspace, and everything inside it follows." },
    { id: "ws-1", kind: "agent", label: "Contract agent", sub: "Agent", x: 410, y: 300, w: CHILD_W, h: CHILD_H, description: "An assistant built for Workspace B. Only people with a role on it can use it." },
    { id: "ws-2", kind: "collection", label: "Contracts", sub: "Folder", x: 410, y: 376, w: CHILD_W, h: CHILD_H, description: "A set of documents in Workspace B. People with a role on it can read it and add documents." },
    { id: "ws-3", kind: "channel", label: "Legal questions", sub: "Channel", x: 410, y: 452, w: CHILD_W, h: CHILD_H, description: "A shared chat in Workspace B. Everyone with a role on it can join in." }
  ]
};

export const nodesFor = (tab: TabId): FlowNode[] => [...COMMON, ...WORKSPACE_NODES[tab]];

export type EdgeKind = "role" | "contains" | "has" | "reads";

export type FlowEdge = {
  id: string;
  from: string;
  to: string;
  /** The role or phrase on the line; empty for a plain parent-child line. */
  label: string;
  kind: EdgeKind;
  /** The line, corner by corner. */
  points: [number, number][];
  /** The middle of the label pill. */
  at?: [number, number];
};

const inWorkspace = (y: number): [number, number][] => [[396, 254], [396, y + CHILD_H / 2], [410, y + CHILD_H / 2]];
const inChats = (y: number): [number, number][] => [[816, 254], [816, y + CHILD_H / 2], [830, y + CHILD_H / 2]];

const COMMON_EDGES: FlowEdge[] = [
  { id: "alex-org", from: "alex", to: "org", label: "Administrator", kind: "role", points: [[1090, 74], [815, 74]], at: [952, 74] },
  { id: "alex-chats", from: "alex", to: "chats", label: "reads, always logged", kind: "reads", points: [[1195, 104], [1195, 222], [1000, 222]], at: [1195, 163] },
  { id: "org-chats", from: "org", to: "chats", label: "personal chats", kind: "has", points: [[695, 104], [695, 150], [900, 150], [900, 190]], at: [800, 150] },
  { id: "chats-pritam", from: "chats", to: "pritam-chats", label: "", kind: "contains", points: inChats(300) },
  { id: "chats-sam", from: "chats", to: "sam-chats", label: "", kind: "contains", points: inChats(376) },
  { id: "chats-lee", from: "chats", to: "lee-chats", label: "", kind: "contains", points: inChats(452) },
  { id: "chats-shared", from: "chats", to: "shared-chat", label: "", kind: "contains", points: inChats(528) }
];

const WORKSPACE_EDGES: Record<TabId, FlowEdge[]> = {
  a: [
    { id: "org-ws", from: "org", to: "ws", label: "has workspace", kind: "has", points: [[695, 104], [695, 150], [490, 150], [490, 190]], at: [575, 150] },
    ...[300, 376, 452, 528].map((y, index): FlowEdge => ({ id: `ws-${index + 1}-in`, from: "ws", to: `ws-${index + 1}`, label: "", kind: "contains", points: inWorkspace(y) })),
    { id: "pritam-ws", from: "pritam", to: "ws", label: "Owner", kind: "role", points: [[204, 300], [272, 300], [272, 222], [380, 222]], at: [272, 261] },
    { id: "team-ws", from: "finance-team", to: "ws", label: "Member", kind: "role", points: [[220, 380], [330, 380], [330, 244], [380, 244]], at: [330, 335] }
  ],
  b: [
    { id: "org-ws", from: "org", to: "ws", label: "has workspace", kind: "has", points: [[695, 104], [695, 150], [490, 150], [490, 190]], at: [575, 150] },
    ...[300, 376, 452].map((y, index): FlowEdge => ({ id: `ws-${index + 1}-in`, from: "ws", to: `ws-${index + 1}`, label: "", kind: "contains", points: inWorkspace(y) })),
    { id: "pritam-ws", from: "pritam", to: "ws", label: "Member", kind: "role", points: [[204, 300], [272, 300], [272, 222], [380, 222]], at: [272, 261] },
    { id: "lee-ws", from: "lee", to: "ws", label: "Owner", kind: "role", points: [[220, 470], [352, 470], [352, 238], [380, 238]], at: [352, 420] }
  ]
};

export const edgesFor = (tab: TabId): FlowEdge[] => [...COMMON_EDGES, ...WORKSPACE_EDGES[tab]];

export const PILL_H = 26;
/** The width of a label pill at the diagram's label size (the same rule as the architecture diagram). */
export const pillWidth = (text: string): number => Math.round(text.length * 9.9 + 18);

export type Rect = { x: number; y: number; w: number; h: number };

/** Where a role pill sits (undefined for a line with no label). */
export function labelRect(edge: FlowEdge): (Rect & { text: string; cx: number; cy: number }) | undefined {
  if (!edge.label || !edge.at) return undefined;
  const [cx, cy] = edge.at;
  const w = pillWidth(edge.label);
  return { x: cx - w / 2, y: cy - PILL_H / 2, w, h: PILL_H, text: edge.label, cx, cy };
}

export const pathOf = (edge: FlowEdge): string => edge.points.map(([x, y], index) => `${index === 0 ? "M" : "L"} ${x} ${y}`).join(" ");

export const nodeById = (id: string, tab: TabId = "a"): FlowNode | undefined => nodesFor(tab).find((node) => node.id === id);
export const edgesOf = (id: string, tab: TabId): FlowEdge[] => edgesFor(tab).filter((edge) => edge.from === id || edge.to === id);
export const neighboursOf = (id: string, tab: TabId): string[] => edgesOf(id, tab).map((edge) => (edge.from === id ? edge.to : edge.from));
export const membersOf = (groupId: string): FlowNode[] => COMMON.filter((node) => node.member === groupId);

export const PEOPLE = COMMON.filter((node) => node.kind === "person");

/** What each person is in each workspace: the same four people, different access. */
export const ROLE_IN: Record<string, Record<TabId, string>> = {
  alex: { a: "Administrator", b: "Administrator" },
  pritam: { a: "Owner", b: "Member" },
  sam: { a: "Member", b: "No access" },
  lee: { a: "No access", b: "Owner" }
};

/** "Pritam: Owner in A · Member in B": the strip under the tabs. */
export function accessText(personId: string): string {
  const person = nodeById(personId);
  const roles = ROLE_IN[personId];
  if (!person || !roles) return "";
  if (roles.a === roles.b) return `${person.label}: ${roles.a} in both`;
  return `${person.label}: ${roles.a} in A · ${roles.b} in B`;
}

export type Reach = { nodes: Set<string>; edges: Set<string> };

/** Everything a person can reach in one tab, and the lines that lead there: an Administrator reaches everything and can read
 *  every personal chat; a role on the workspace, given to the person or to a group they are in, reaches the workspace and what
 *  it contains; everyone reaches their own chats and the chats shared with them. */
export function reachOf(personId: string, tab: TabId): Reach {
  const nodes = new Set<string>([personId]);
  const edges = new Set<string>();
  const person = nodeById(personId, tab);
  if (!person) return { nodes, edges };
  const all = edgesFor(tab);
  const reachWorkspace = () => {
    nodes.add("ws");
    all.filter((edge) => edge.kind === "contains" && edge.from === "ws").forEach((edge) => { edges.add(edge.id); nodes.add(edge.to); });
  };
  const reachChats = (only?: (chat: FlowNode) => boolean) => {
    nodes.add("chats");
    all.filter((edge) => edge.kind === "contains" && edge.from === "chats").forEach((edge) => {
      const chat = nodeById(edge.to, tab);
      if (chat && (!only || only(chat))) { edges.add(edge.id); nodes.add(chat.id); }
    });
  };
  const sources = new Set<string>([personId]);
  if (person.member) sources.add(person.member);
  for (const edge of all) {
    if (edge.kind !== "role" || !sources.has(edge.from)) continue;
    edges.add(edge.id);
    nodes.add(edge.from);
    if (edge.to === "org") {
      nodes.add("org");
      all.filter((candidate) => candidate.kind === "has").forEach((candidate) => edges.add(candidate.id));
      reachWorkspace();
    } else {
      reachWorkspace();
    }
  }
  const reads = all.find((edge) => edge.kind === "reads" && sources.has(edge.from));
  if (reads) { edges.add(reads.id); reachChats(); }
  else reachChats((chat) => chat.owner === personId || (chat.sharedWith ?? []).includes(personId));
  return { nodes, edges };
}

/** "Can see: ... Cannot see: ..." for a person in one tab, worked out from the data. */
export function seeText(personId: string, tab: TabId): string {
  const reach = reachOf(personId, tab);
  const other: TabId = tab === "a" ? "b" : "a";
  if (reach.nodes.has("org")) return `Can see: ${tabName(tab)} and everything inside it, ${tabName(other)}, and every personal chat (each reading is logged).`;
  const workspace = reach.nodes.has("ws");
  const chats = nodesFor(tab).filter((node) => node.kind === "chat" && reach.nodes.has(node.id)).map((node) => node.label);
  const can = [workspace ? `${tabName(tab)} and everything inside it` : "", chats.length ? `their own chats${chats.includes("Shared chat") ? " and a chat shared with them" : ""}` : ""].filter(Boolean);
  const text = `Can see: ${can.join(", plus ")}.`;
  return workspace ? text : `${text} Cannot see: ${tabName(tab)}.`;
}

/** The sentence shown under the strip for the followed person, in the current tab. */
export function captionOf(personId: string, tab: TabId): string {
  const sentences: Record<string, Record<TabId, string>> = {
    alex: {
      a: "Alex is an Administrator of Acme Corp, so Alex can see and manage everything in Workspace A, and Workspace B too. Alex can also read personal chats, and every reading is logged.",
      b: "Alex is an Administrator of Acme Corp, so Alex can see and manage everything in Workspace B, and Workspace A too. Alex can also read personal chats, and every reading is logged."
    },
    pritam: {
      a: "Pritam is an Owner of Workspace A, so Pritam manages its agents, documents and channels. Pritam's chats stay private. Switch to Workspace B: there Pritam is only a Member.",
      b: "In Workspace B Pritam is only a Member: Pritam can use its agents, documents and channels but cannot manage them. In Workspace A Pritam is an Owner."
    },
    sam: {
      a: "Sam is a Member of Workspace A through the Finance team, so Sam can use its agents, documents and channels. Sam's chats are private. In Workspace B, Sam has no access.",
      b: "Sam has no role in Workspace B, so it stays hidden from Sam, even though Sam is a Member of Workspace A. Sam's own chats stay private."
    },
    lee: {
      a: "Lee has no role in Workspace A, so it stays hidden from Lee. Lee's own chats stay private. In Workspace B, Lee is an Owner.",
      b: "Lee is an Owner of Workspace B, so Lee manages its agents, documents and channels. Workspace A stays hidden from Lee."
    }
  };
  return sentences[personId]?.[tab] ?? "";
}

/** The info panel text of a node: what it is and, for a person, what they can and cannot see in the current tab. */
export function describe(node: FlowNode, tab: TabId): string {
  return node.kind === "person" ? `${node.description} ${tabLabel(tab)}: ${ROLE_IN[node.id]?.[tab] === "No access" ? "no role" : `${ROLE_IN[node.id]?.[tab]}`}. ${seeText(node.id, tab)}` : node.description;
}

export type Connection = { text: string; label: string };

/** What a node is joined to, in words for the info panel. */
export function connectionsOf(id: string, tab: TabId): Connection[] {
  const node = nodeById(id, tab);
  const items = edgesOf(id, tab).flatMap((edge): Connection[] => {
    const outgoing = edge.from === id;
    const other = nodeById(outgoing ? edge.to : edge.from, tab);
    if (!other) return [];
    if (edge.kind === "contains") return [{ text: outgoing ? `Contains ${other.label}` : `Lives inside ${other.label}`, label: "" }];
    if (edge.kind === "has") return [{ text: outgoing ? `Has ${other.label}` : `Belongs to ${other.label}`, label: "" }];
    if (edge.kind === "reads") return [{ text: outgoing ? `Can read ${other.label}, and every reading is logged` : `${other.label} can read these chats, and every reading is logged`, label: "logged" }];
    return [{ text: outgoing ? `${edge.label} on ${other.label}` : `${other.label}: ${edge.label}`, label: "role" }];
  });
  if (node?.member) {
    const group = nodeById(node.member, tab);
    if (group) items.push({ text: `In the group ${group.label}`, label: "member" });
  }
  if (node?.kind === "group") membersOf(id).forEach((member) => items.push({ text: `${member.label} is in this group`, label: "member" }));
  return items;
}
