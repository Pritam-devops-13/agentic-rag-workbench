import { formatRelative } from "@/lib/format";
import type { RegistryAgent } from "@/lib/types";

export type AgentChip = { key: string; label: string; count: number };
export type AgentSort = "name" | "updated" | "starred";
export type AgentStatus = "all" | "live" | "waiting";
export type AgentLayout = "grid" | "list";
export type AgentIconKey = "calculator" | "date" | "lookup" | "bot";

export const ALL_CHIP = "all";
export const PLATFORM_CHIP = "platform";
export const ORGANIZATION_CHIP = "organization";
export const TINT_COUNT = 6;
export const MAX_TAGS = 3;

/** The chip an agent is filed under: where it lives (the platform's, one workspace's, or nowhere in particular). */
export function chipKeyOf(agent: RegistryAgent): string {
  if (agent.source === "platform") return PLATFORM_CHIP;
  return agent.project_id ? `workspace:${agent.project_id}` : ORGANIZATION_CHIP;
}

/** "All", then the platform's agents, then one chip per workspace that has agents (by name), then agents with no workspace.
 *  A place with no agents has no chip. `workspaces` names the workspaces the caller knows; an agent's own `project_name` is
 *  the fallback, and "A workspace" is what is left when neither says. */
export function agentChips(agents: RegistryAgent[], workspaces: Array<{ id: string; name: string }> = []): AgentChip[] {
  const names = new Map(workspaces.map((item) => [item.id, item.name]));
  let platform = 0;
  let loose = 0;
  const byWorkspace = new Map<string, AgentChip>();
  for (const agent of agents) {
    if (agent.source === "platform") platform += 1;
    else if (agent.project_id) {
      const chip = byWorkspace.get(agent.project_id) ?? { key: `workspace:${agent.project_id}`, label: names.get(agent.project_id) || agent.project_name?.trim() || "A workspace", count: 0 };
      chip.count += 1;
      byWorkspace.set(agent.project_id, chip);
    } else loose += 1;
  }
  const chips: AgentChip[] = [{ key: ALL_CHIP, label: "All", count: agents.length }];
  if (platform) chips.push({ key: PLATFORM_CHIP, label: "Platform", count: platform });
  [...byWorkspace.values()].sort((a, b) => a.label.localeCompare(b.label) || a.key.localeCompare(b.key)).forEach((chip) => chips.push(chip));
  if (loose) chips.push({ key: ORGANIZATION_CHIP, label: "Organization-wide", count: loose });
  return chips;
}

const humanize = (value: string) => value.replace(/[_-]+/g, " ").trim().replace(/^./, (first) => first.toUpperCase());

/** What a card shows as tags: "Platform" first for a platform agent, then its tools, then the model it names. */
export function agentTags(agent: RegistryAgent): string[] {
  return [
    ...(agent.source === "platform" ? ["Platform"] : []),
    ...agent.tools.map(humanize),
    ...(agent.model ? [agent.model] : [])
  ];
}

/** The first `max` tags, and how many more there are. */
export function visibleTags(tags: string[], max: number = MAX_TAGS): { shown: string[]; more: number } {
  return { shown: tags.slice(0, max), more: Math.max(0, tags.length - max) };
}

const TOOL_ICONS: Record<string, AgentIconKey> = { calculator: "calculator", date: "date", lookup: "lookup" };

/** The icon of the first tool the agent has an icon for; a bot for an agent with none. */
export function agentIcon(agent: RegistryAgent): AgentIconKey {
  for (const tool of agent.tools) if (TOOL_ICONS[tool]) return TOOL_ICONS[tool];
  return "bot";
}

/** 0 to TINT_COUNT - 1, the same for the same name every time. */
export function agentTint(name: string): number {
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash % TINT_COUNT;
}

/** The agents whose name, description, tags or model contain the text (case does not matter); everything for an empty search. */
export function matchAgents(agents: RegistryAgent[], search: string): RegistryAgent[] {
  const needle = search.trim().toLowerCase();
  if (!needle) return agents;
  return agents.filter((agent) => [agent.name, agent.description, ...agentTags(agent)].some((text) => text.toLowerCase().includes(needle)));
}

export function filterByChip(agents: RegistryAgent[], chip: string): RegistryAgent[] {
  return chip === ALL_CHIP ? agents : agents.filter((agent) => chipKeyOf(agent) === chip);
}

/** Every agent that is listed is live; "waiting" is the ones with a newer version waiting on staging. */
export function filterByStatus(agents: RegistryAgent[], status: AgentStatus): RegistryAgent[] {
  if (status === "waiting") return agents.filter((agent) => agent.staging_version != null);
  return agents;
}

const byName = (a: RegistryAgent, b: RegistryAgent) => a.name.localeCompare(b.name);
const timeOf = (agent: RegistryAgent) => {
  const time = agent.updated_at ? new Date(agent.updated_at).getTime() : Number.NaN;
  return Number.isNaN(time) ? null : time;
};

/** "name": A to Z. "updated": newest first, agents with no time last. "starred": starred ones first, each part by name. */
export function sortAgents(agents: RegistryAgent[], sort: AgentSort, starred: ReadonlySet<string> = new Set()): RegistryAgent[] {
  const list = [...agents];
  if (sort === "updated") {
    return list.sort((a, b) => {
      const [x, y] = [timeOf(a), timeOf(b)];
      if (x === null && y === null) return byName(a, b);
      if (x === null) return 1;
      if (y === null) return -1;
      return y - x || byName(a, b);
    });
  }
  if (sort === "starred") return list.sort((a, b) => Number(starred.has(b.name)) - Number(starred.has(a.name)) || byName(a, b));
  return list.sort(byName);
}

/** "Updated 2 hours ago", "Updated yesterday", "Updated 28 Oct 2026"; empty when the API sent no time. */
export function updatedLabel(value: string | null | undefined, now: Date = new Date()): string {
  const text = formatRelative(value, now);
  if (!text) return "";
  return /\bago$|^Just now$|^Yesterday$/.test(text) ? `Updated ${text.charAt(0).toLowerCase()}${text.slice(1)}` : `Updated ${text}`;
}

// ── what this browser remembers ──────────────────────────────────────────────

export const PREFS_KEY = "agent-library-prefs";
export const STARS_KEY = "agent-library-stars";

export type AgentPrefs = { layout: AgentLayout; sort: AgentSort; chip: string };
export const DEFAULT_PREFS: AgentPrefs = { layout: "grid", sort: "name", chip: ALL_CHIP };

const isLayout = (value: unknown): value is AgentLayout => value === "grid" || value === "list";
const isSort = (value: unknown): value is AgentSort => value === "name" || value === "updated" || value === "starred";

/** What was saved, or the defaults for anything missing, unreadable or refused by the browser. */
export function readPrefs(): AgentPrefs {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? "null");
    if (parsed && typeof parsed === "object") {
      const { layout, sort, chip } = parsed as Record<string, unknown>;
      return { layout: isLayout(layout) ? layout : DEFAULT_PREFS.layout, sort: isSort(sort) ? sort : DEFAULT_PREFS.sort, chip: typeof chip === "string" && chip ? chip : DEFAULT_PREFS.chip };
    }
  } catch { /* nothing saved, or the browser refuses: the defaults */ }
  return DEFAULT_PREFS;
}

export function writePrefs(prefs: AgentPrefs): void {
  try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* the choice is just not remembered */ }
}

export function readStars(): string[] {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STARS_KEY) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

export function writeStars(names: string[]): void {
  try { window.localStorage.setItem(STARS_KEY, JSON.stringify(names)); } catch { /* the star is just not remembered */ }
}
