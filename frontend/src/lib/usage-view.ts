/** What the administrator's Analytics screen works out from the usage report (GET /org/usage): the chart's scale, the percentages on
 *  the cards, a few plain observations, and the CSV export. Pure, so each rule is tested on its own and the components only draw it.
 *  Counts only: nothing here knows what was asked or answered, and no money. */

import { formatDay, formatTokens, type OrgUsage, type UsageTotals } from "@/lib/org-usage";

export type Series = "all" | "sent" | "written";

export const SERIES: Array<{ value: Series; label: string }> = [
  { value: "all", label: "All" },
  { value: "sent", label: "Sent" },
  { value: "written", label: "Written" }
];

export type Day = UsageTotals & { day: string };

/** One day's figure for the series shown: everything, what was sent to the models, or what they wrote. */
export function seriesValue(day: UsageTotals, series: Series): number {
  return series === "sent" ? day.input_tokens : series === "written" ? day.output_tokens : day.total_tokens;
}

/** A share of the whole to one decimal ("36.8%"), without a pointless ".0" ("50%"); "<0.1%" for a sliver and "0%" for nothing. */
export function percentOf(part: number, whole: number): string {
  if (whole <= 0 || part <= 0) return "0%";
  const percent = (part / whole) * 100;
  if (percent < 0.1) return "<0.1%";
  const text = percent.toFixed(1);
  return `${text.endsWith(".0") ? text.slice(0, -2) : text}%`;
}

/** The average size of a model call, whole tokens; null when there were no calls. */
export const tokensPerCall = (totals: UsageTotals): number | null => (totals.calls > 0 ? Math.round(totals.total_tokens / totals.calls) : null);

/** A figure short enough for an axis or the top of a bar: 950, "12.3k", "1.2M". Under ten thousand it is written out. */
export function formatCompact(value: number): string {
  const trim = (text: string) => (text.endsWith(".0") ? text.slice(0, -2) : text);
  if (value < 10_000) return formatTokens(value);
  if (value < 1_000_000) return `${trim((value / 1000).toFixed(value < 100_000 ? 1 : 0))}k`;
  return `${trim((value / 1_000_000).toFixed(value < 10_000_000 ? 1 : 0))}M`;
}

/** A very large count short enough for a card: "12.3M", "1.2B". One decimal, never a pointless ".0". */
export function formatBig(value: number): string {
  const trim = (text: string) => (text.endsWith(".0") ? text.slice(0, -2) : text);
  return value >= 1_000_000_000 ? `${trim((value / 1_000_000_000).toFixed(1))}B` : `${trim((value / 1_000_000).toFixed(1))}M`;
}

/** The top of the chart and the gridlines up to it, at round whole numbers (1, 2 or 5 times a power of ten) and at most five of them:
 *  5000 for 4800, 15 for 12. The tallest bar is never taller than the chart, and a figure is never a fraction of a token. Nothing used
 *  still gets a small scale rather than a broken one. */
export function niceScale(max: number): { top: number; ticks: number[] } {
  if (!(max > 0) || !Number.isFinite(max)) return { top: 1, ticks: [0, 1] };
  let step = 1;
  for (let magnitude = 1; ; magnitude *= 10) {
    const found = [1, 2, 5].map((multiple) => multiple * magnitude).find((candidate) => Math.ceil(max / candidate) <= 5);
    if (found !== undefined) { step = found; break; }
  }
  const top = Math.ceil(max / step) * step;
  const ticks: number[] = [];
  for (let value = 0; value <= top; value += step) ticks.push(value);
  return { top, ticks };
}

/** How many days apart the dates under the chart are, so that they never run into each other: every day up to ten, then about eight in all. */
export const labelStep = (count: number): number => (count <= 10 ? 1 : Math.ceil(count / 8));

/** Whether the day at ``index`` of ``count`` carries a date. The last day does too when it is far enough from the one before it. */
export function isLabelled(index: number, count: number): boolean {
  const step = labelStep(count);
  return index % step === 0 || (index === count - 1 && step > 1 && ((count - 1) % step) * 2 >= step);
}

/** Which bars carry their figure: all of them when there are few, else only the highest, so the chart is never a row of colliding numbers. */
export function valueLabelled(values: number[]): Set<number> {
  const shown = new Set<number>();
  if (values.length <= 12) values.forEach((value, index) => { if (value > 0) shown.add(index); });
  else { const peak = Math.max(...values); if (peak > 0) shown.add(values.indexOf(peak)); }
  return shown;
}

/** Days with any use, of all days in the period. */
export const activeDays = (days: Day[]): { active: number; of: number } => ({ active: days.filter((day) => day.total_tokens > 0).length, of: days.length });

/** The last day with any use, or null. */
export function lastActiveDay(days: Day[]): string | null {
  for (let index = days.length - 1; index >= 0; index -= 1) if (days[index].total_tokens > 0) return days[index].day;
  return null;
}

export type FilterableRow = { label: string; note?: string };

/** The rows whose name (or its second line, such as an e-mail address) contains what was typed, ignoring case and spaces at the ends. */
export function filterRows<T extends FilterableRow>(rows: T[], query: string): T[] {
  const needle = query.trim().toLowerCase();
  return needle === "" ? rows : rows.filter((row) => `${row.label} ${row.note ?? ""}`.toLowerCase().includes(needle));
}

/** A few observations worth a sentence, each worked out from the figures and shown only when it is true and says something: a model or a
 *  person that accounts for most of the use (with others to compare against), and a day far busier than the usual one. Nothing at all
 *  is a normal answer. Names go in already labelled (a model by its provider's id, a person by name). */
export function observations(usage: OrgUsage, modelName: (model: string) => string, personName: (userId: string) => string): string[] {
  const found: string[] = [];
  const whole = usage.totals.total_tokens;
  if (whole <= 0) return found;

  const active = usage.by_day.filter((day) => day.total_tokens > 0);
  if (active.length >= 3) {
    const mean = active.reduce((sum, day) => sum + day.total_tokens, 0) / active.length;
    const busiest = active.reduce((top, day) => (day.total_tokens > top.total_tokens ? day : top));
    const ratio = busiest.total_tokens / mean;
    if (ratio >= 2) found.push(`${formatDay(busiest.day)} was the busiest day: ${formatTokens(busiest.total_tokens)} tokens, ${ratio.toFixed(1)} times the average day with use.`);
  }

  const topModel = [...usage.by_model].sort((a, b) => b.total_tokens - a.total_tokens)[0];
  if (usage.by_model.length >= 2 && topModel && topModel.total_tokens / whole >= 0.7) found.push(`${modelName(topModel.model)} accounts for ${percentOf(topModel.total_tokens, whole)} of all tokens.`);

  const topPerson = [...usage.by_user].sort((a, b) => b.total_tokens - a.total_tokens)[0];
  if (usage.by_user.length >= 3 && topPerson && topPerson.total_tokens / whole >= 0.5) found.push(`${personName(topPerson.user_id)} used ${percentOf(topPerson.total_tokens, whole)} of all tokens.`);

  return found;
}

// ── CSV ────────────────────────────────────────────────────────────────────

/** One CSV cell. A name that starts with = + - @ (or a tab or return) would be run as a formula by a spreadsheet, and names are typed by
 *  people, so it is written as text; a cell with a comma, quote or line break is quoted. */
export function csvCell(value: string | number): string {
  if (typeof value === "number") return String(value);
  let text = value;
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

export type CsvNames = {
  model: (model: string) => string;
  workspace: (projectId: string | null) => string;
  person: (userId: string) => { name: string; detail: string };
};

const HEADER = ["section", "name", "detail", "sent_tokens", "written_tokens", "total_tokens", "calls"];

/** The report as one flat table (a row per day, model, workspace, person, and person within workspace), for a spreadsheet. A byte-order mark
 *  leads it so that Excel reads names with accents as they are. */
export function usageCsv(usage: OrgUsage, names: CsvNames): string {
  const row = (section: string, name: string, detail: string, totals: UsageTotals) => [section, name, detail, totals.input_tokens, totals.output_tokens, totals.total_tokens, totals.calls].map(csvCell).join(",");
  const lines = [HEADER.join(",")];
  for (const day of usage.by_day) lines.push(row("day", day.day, "", day));
  for (const item of usage.by_model) lines.push(row("model", names.model(item.model), "", item));
  for (const item of usage.by_workspace) lines.push(row("workspace", names.workspace(item.project_id), "", item));
  for (const item of usage.by_user) { const who = names.person(item.user_id); lines.push(row("person", who.name, who.detail, item)); }
  for (const item of usage.by_workspace_user) { const who = names.person(item.user_id); lines.push(row("workspace_person", who.name, names.workspace(item.project_id), item)); }
  return `﻿${lines.join("\r\n")}\r\n`;
}

/** A file name for the export that says which days it covers. */
export const csvFilename = (usage: OrgUsage): string => `token-usage_${usage.first}_to_${usage.last}.csv`.replace(/[^A-Za-z0-9_.-]/g, "-");
