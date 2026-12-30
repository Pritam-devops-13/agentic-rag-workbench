import type { UsagePeriod, UsageTotals } from "@/lib/org-usage";
import { usageLabel } from "@/lib/model-labels";
import { csvCell } from "@/lib/usage-view";

/** What the platform supervisor sees (GET /platform/usage and /platform/organizations/{id}/usage): the organization's own
 *  numbers plus money. Counts and dollars only: nothing that anyone asked or answered. */

export type MoneyTotals = UsageTotals & {
  /** The cost of the calls that have a price. */
  cost_usd: number;
  /** Calls whose model has no price: above 0, the cost is incomplete. */
  unpriced_calls: number;
};

export type Range = { low: number; expected: number; high: number };

export type MonthProjection = {
  month: string;
  remaining_days: number;
  /** The full days the daily rate is averaged over; 0 means no history yet, and the figures are month to date. */
  basis_days: number;
  month_to_date_tokens: number;
  tokens: Range;
  month_to_date_cost_usd: number;
  cost_usd: Range;
  cost_incomplete: boolean;
  /** Dollars spent on each day of the month so far, the 1st first and today last. Empty on a list of organizations, and absent from an API that predates it. */
  daily_cost_usd?: number[];
};

export type BudgetSummary = { monthly_budget_usd: number; mode: "hard" | "soft"; spent_usd: number; percent: number | null; state: "ok" | "warning" | "over" };

export type OrganizationUsage = { tenant_id: string; name: string | null; totals: MoneyTotals; projection: MonthProjection; /** null: no monthly budget is set. */ budget: BudgetSummary | null };

export type PlatformUsage = {
  period: UsagePeriod;
  first: string;
  last: string;
  totals: MoneyTotals;
  projection: MonthProjection;
  /** Every model's use across all organizations, largest first (absent from an API that predates it). */
  by_model?: Array<MoneyTotals & { model: string; model_id?: string | null }>;
  organizations: OrganizationUsage[];
  names_complete: boolean;
};

export type OrganizationDetail = {
  tenant_id: string;
  name: string | null;
  period: UsagePeriod;
  first: string;
  last: string;
  totals: MoneyTotals;
  projection: MonthProjection;
  /** The monthly budget the supervisor set (null: none), for the cost chart's budget line. */
  budget?: BudgetSummary | null;
  by_day: Array<MoneyTotals & { day: string }>;
  by_model: Array<MoneyTotals & { model: string; model_id?: string | null }>;
  by_workspace: Array<MoneyTotals & { project_id: string | null; name: string | null }>;
  by_user: Array<MoneyTotals & { user_id: string; name: string | null }>;
  by_workspace_user: Array<MoneyTotals & { project_id: string | null; user_id: string; name: string | null }>;
  names_complete: boolean;
};

const small = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 4, maximumFractionDigits: 4 });
const normal = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** The smallest amount written out: below it a real but tiny cost is "<$0.0001", never "$0.0000", which reads as nothing at all. */
const SMALLEST = 0.0001;

/** Dollars: two decimals from a dollar up, four below it (model calls cost cents and fractions of a cent). */
export function formatUsd(value: number): string {
  if (value > 0 && value < SMALLEST / 2) return `<${small.format(SMALLEST)}`;
  return Math.abs(value) >= 1 || value === 0 ? normal.format(value) : small.format(value);
}

/** "$12.40 to $15.10", or one figure when the range has no width. */
export function formatRange(range: Range): string {
  const low = formatUsd(range.low);
  const high = formatUsd(range.high);
  return low === high ? low : `${low} to ${high}`;
}

/** The organization's name, else its id (a name WorkOS did not give). */
export const organizationLabel = (org: { tenant_id: string; name: string | null }): string => org.name ?? org.tenant_id;

/** A person's name; an id with no name is a former member (or a directory that could not be read). */
export const personName = (userId: string, name: string | null): string => name ?? (userId.length > 14 ? `Former member (${userId.slice(-6)})` : `Former member (${userId})`);

/** A workspace's name, "No workspace" for none, or a deleted one by a short id. */
export function workspaceName(projectId: string | null, name: string | null): string {
  if (projectId === null) return "No workspace";
  return name ?? `Deleted workspace (${projectId.slice(-6)})`;
}

/** Why a projection may be off, in a line that fits under a figure (the chart says the rest); null when there is nothing to warn about. */
export function projectionCaveat(p: MonthProjection): string | null {
  if (p.basis_days === 0) return "Not enough history yet";
  return null;
}

/** Every organization's row as a CSV, for a spreadsheet: what it used, spent, is projected to spend and how it stands against its budget. */
export function platformUsageCsv(usage: PlatformUsage): string {
  const lines = [["organization", "sent_tokens", "written_tokens", "total_tokens", "calls", "cost_usd", "unpriced_calls", "month_end_expected_usd", "budget_state", "budget_spent_usd", "budget_limit_usd"].join(",")];
  for (const org of usage.organizations) {
    const budget = org.budget;
    lines.push([organizationLabel(org), org.totals.input_tokens, org.totals.output_tokens, org.totals.total_tokens, org.totals.calls, org.totals.cost_usd, org.totals.unpriced_calls, org.projection.cost_usd.expected, budget ? budget.state : "none", budget ? budget.spent_usd : "", budget ? budget.monthly_budget_usd : ""].map(csvCell).join(","));
  }
  return `\uFEFF${lines.join("\r\n")}\r\n`;
}

/** A file name for that export that says which days it covers. */
export const platformCsvFilename = (usage: PlatformUsage): string => `platform-usage_${usage.first}_to_${usage.last}.csv`.replace(/[^A-Za-z0-9_.-]/g, "-");

/** One organization's report as a CSV (a row per day, model, workspace, person, and person within workspace), with what each cost. */
export function organizationUsageCsv(usage: OrganizationDetail): string {
  const lines = [["section", "name", "detail", "sent_tokens", "written_tokens", "total_tokens", "calls", "cost_usd", "unpriced_calls"].join(",")];
  const row = (section: string, name: string, detail: string, t: MoneyTotals) => lines.push([section, name, detail, t.input_tokens, t.output_tokens, t.total_tokens, t.calls, t.cost_usd, t.unpriced_calls].map(csvCell).join(","));
  const workspaces = new Map(usage.by_workspace.map((item) => [item.project_id, workspaceName(item.project_id, item.name)]));
  for (const item of usage.by_day) row("day", item.day, "", item);
  for (const item of usage.by_model) row("model", usageLabel(item), "", item);
  for (const item of usage.by_workspace) row("workspace", workspaceName(item.project_id, item.name), "", item);
  for (const item of usage.by_user) row("person", personName(item.user_id, item.name), "", item);
  for (const item of usage.by_workspace_user) row("workspace_person", personName(item.user_id, item.name), workspaces.get(item.project_id) ?? workspaceName(item.project_id, null), item);
  return `\uFEFF${lines.join("\r\n")}\r\n`;
}

/** A file name for that export: the organization's id (always safe in a file name) and the days it covers. */
export const organizationCsvFilename = (usage: OrganizationDetail): string => `usage_${usage.tenant_id}_${usage.first}_to_${usage.last}.csv`.replace(/[^A-Za-z0-9_.-]/g, "-");
