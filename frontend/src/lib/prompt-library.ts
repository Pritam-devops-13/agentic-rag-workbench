import { formatRelative } from "@/lib/format";
import type { PromptSummary } from "@/lib/types";

export type PromptChip = { key: string; label: string; count: number };
export type PromptSort = "name" | "updated" | "variables";
export type PromptLayout = "grid" | "list";

export const ALL_CHIP = "all";
export const PLATFORM_CHIP = "platform";
export const ORGANIZATION_CHIP = "organization";
export const MAX_VARIABLES = 4;
export const TINT_COUNT = 6;

/** "All", then "Platform" and "Your organization", each only when it has templates. */
export function promptChips(prompts: PromptSummary[]): PromptChip[] {
  const platform = prompts.filter((item) => item.source === "platform").length;
  const own = prompts.length - platform;
  const chips: PromptChip[] = [{ key: ALL_CHIP, label: "All", count: prompts.length }];
  if (platform) chips.push({ key: PLATFORM_CHIP, label: "Platform", count: platform });
  if (own) chips.push({ key: ORGANIZATION_CHIP, label: "Your organization", count: own });
  return chips;
}

export function filterByChip(prompts: PromptSummary[], chip: string): PromptSummary[] {
  return chip === ALL_CHIP ? prompts : prompts.filter((item) => item.source === chip);
}

/** The templates whose name, description or a variable name contains the text (case does not matter). */
export function matchPrompts(prompts: PromptSummary[], search: string): PromptSummary[] {
  const needle = search.trim().toLowerCase();
  if (!needle) return prompts;
  return prompts.filter((item) => [item.name, item.description, ...item.variables].some((text) => text.toLowerCase().includes(needle)));
}

const byName = (a: PromptSummary, b: PromptSummary) => a.name.localeCompare(b.name);
const timeOf = (item: PromptSummary) => {
  const time = item.updated_at ? new Date(item.updated_at).getTime() : Number.NaN;
  return Number.isNaN(time) ? null : time;
};

/** "name": A to Z. "updated": newest first, templates with no time last. "variables": most variables first, then by name. */
export function sortPrompts(prompts: PromptSummary[], sort: PromptSort): PromptSummary[] {
  const list = [...prompts];
  if (sort === "updated") {
    return list.sort((a, b) => {
      const [x, y] = [timeOf(a), timeOf(b)];
      if (x === null && y === null) return byName(a, b);
      if (x === null) return 1;
      if (y === null) return -1;
      return y - x || byName(a, b);
    });
  }
  if (sort === "variables") return list.sort((a, b) => b.variables.length - a.variables.length || byName(a, b));
  return list.sort(byName);
}

/** The first `max` variable names, and how many more there are. */
export function visibleVariables(variables: string[], max: number = MAX_VARIABLES): { shown: string[]; more: number } {
  return { shown: variables.slice(0, max), more: Math.max(0, variables.length - max) };
}

/** "v3 · updated 2 days ago", or just "v3" when the API sent no time. */
export function versionLine(item: Pick<PromptSummary, "label" | "updated_at">, now: Date = new Date()): string {
  const text = formatRelative(item.updated_at, now);
  if (!text) return item.label;
  const phrase = /\bago$|^Just now$|^Yesterday$/.test(text) ? `${text.charAt(0).toLowerCase()}${text.slice(1)}` : `on ${text}`;
  return `${item.label} · updated ${phrase}`;
}

/** 0 to TINT_COUNT - 1, the same for the same name every time. */
export function promptTint(name: string): number {
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash % TINT_COUNT;
}

// ── what this browser remembers ──────────────────────────────────────────────

export const PREFS_KEY = "prompt-library-prefs";

export type PromptPrefs = { layout: PromptLayout; sort: PromptSort; chip: string };
export const DEFAULT_PREFS: PromptPrefs = { layout: "grid", sort: "name", chip: ALL_CHIP };

const isLayout = (value: unknown): value is PromptLayout => value === "grid" || value === "list";
const isSort = (value: unknown): value is PromptSort => value === "name" || value === "updated" || value === "variables";

/** What was saved, or the defaults for anything missing, unreadable or refused by the browser. */
export function readPrefs(): PromptPrefs {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? "null");
    if (parsed && typeof parsed === "object") {
      const { layout, sort, chip } = parsed as Record<string, unknown>;
      return { layout: isLayout(layout) ? layout : DEFAULT_PREFS.layout, sort: isSort(sort) ? sort : DEFAULT_PREFS.sort, chip: typeof chip === "string" && chip ? chip : DEFAULT_PREFS.chip };
    }
  } catch { /* nothing saved, or the browser refuses: the defaults */ }
  return DEFAULT_PREFS;
}

export function writePrefs(prefs: PromptPrefs): void {
  try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* the choice is just not remembered */ }
}
