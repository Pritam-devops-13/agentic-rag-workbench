/** The organization's token use (GET /org/usage): its shape, and the small calculations the Analytics screen shows.
 *  Counts only: the ledger behind it never holds what was asked or answered, and no dollar figure is shown here. */

export type UsagePeriod = "today" | "7d" | "30d" | "month";

export const PERIODS: Array<{ value: UsagePeriod; label: string }> = [
  { value: "month", label: "This month" },
  { value: "30d", label: "30 days" },
  { value: "7d", label: "7 days" },
  { value: "today", label: "Today" }
];

export type UsageTotals = {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  /** Of the total, the tokens the provider did not break down (a rough estimate). */
  estimated_tokens: number;
};

export type OrgUsage = {
  period: UsagePeriod;
  first: string;
  last: string;
  totals: UsageTotals;
  by_day: Array<UsageTotals & { day: string }>;
  /** model_id: what its provider calls it (absent from an API that predates it). */
  by_model: Array<UsageTotals & { model: string; model_id?: string | null }>;
  /** project_id is null for spend made in no workspace (personal chat, a question to the whole organization's documents). */
  by_workspace: Array<UsageTotals & { project_id: string | null }>;
  by_user: Array<UsageTotals & { user_id: string }>;
  by_workspace_user: Array<UsageTotals & { project_id: string | null; user_id: string }>;
};

export const NO_WORKSPACE_LABEL = "No workspace";
export const NO_WORKSPACE_NOTE = "Personal chat and questions to the whole organization's documents";

const numbers = new Intl.NumberFormat("en-US");

/** 1234567 -> "1,234,567". */
export const formatTokens = (value: number): string => numbers.format(Math.round(value));

/** A share of the whole as a whole percent; "<1%" when something was used but rounds to nothing, and 0% for nothing. */
export function formatShare(part: number, whole: number): string {
  if (whole <= 0 || part <= 0) return "0%";
  const percent = (part / whole) * 100;
  return percent < 1 ? "<1%" : `${Math.round(percent)}%`;
}

/** "5 Nov" for one day, "1 Nov to 5 Nov" for several: never "5 Nov to 5 Nov". */
export const formatSpan = (first: string, last: string): string => (first === last ? formatDay(first) : `${formatDay(first)} to ${formatDay(last)}`);

/** The width (0 to 100) of a bar for ``part`` against the largest value shown. */
export function barWidth(part: number, largest: number): number {
  if (largest <= 0 || part <= 0) return 0;
  return Math.max(2, Math.min(100, (part / largest) * 100));
}

/** "2026-11-04" -> "4 Nov"; the date is read as plain text, never through a time zone that could move it a day. */
export function formatDay(day: string): string {
  const [, month, date] = day.split("-").map(Number);
  const names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return month >= 1 && month <= 12 && date ? `${date} ${names[month - 1]}` : day;
}

export type Names = { people: Map<string, { name: string; email: string }>; workspaces: Map<string, string> };

/** A person's name, else their e-mail, else a short form of the id (someone who has left the organization). */
export function personLabel(userId: string, names: Names): string {
  const found = names.people.get(userId);
  if (found?.name) return found.name;
  if (found?.email) return found.email;
  return userId.length > 14 ? `Former member (${userId.slice(-6)})` : `Former member (${userId})`;
}

export function workspaceLabel(projectId: string | null, names: Names): string {
  if (projectId === null) return NO_WORKSPACE_LABEL;
  return names.workspaces.get(projectId) ?? `Deleted workspace (${projectId.slice(-6)})`;
}

/** The people of one workspace (or of no workspace: null), largest use first. */
export function peopleIn(usage: OrgUsage, projectId: string | null) {
  return usage.by_workspace_user.filter((row) => row.project_id === projectId).sort((a, b) => b.total_tokens - a.total_tokens);
}

/** Whether anything was used in the period at all. */
export const isQuiet = (usage: OrgUsage): boolean => usage.totals.total_tokens === 0 && usage.totals.calls === 0;
