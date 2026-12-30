/** Limits on an organization's use of models: what the platform supervisor sets, and how the organization's administrator splits
 *  the monthly budget among its workspaces (GET/PUT /platform/organizations/{id}/limits, GET /org/budget, PUT /org/budget/shares). */

export type BudgetState = "none" | "ok" | "warning" | "over";

export type OrganizationLimits = {
  /** null: no monthly budget. */
  monthly_budget_usd: number | null;
  /** hard refuses at 100%; soft never refuses and is only flagged. */
  budget_mode: "hard" | "soft";
  /** null: no limit. */
  tokens_per_minute: number | null;
  /** null: every model the platform offers. */
  allowed_models: string[] | null;
};

export type BudgetStatus = { spent_usd: number; percent: number | null; state: BudgetState };

export type ShareLine = {
  /** null: spend that is in no workspace ("everything else"). */
  project_id: string | null;
  name: string | null;
  /** null: this workspace has no share of its own. */
  share_usd: number | null;
  spent_usd: number;
  percent: number | null;
  state: BudgetState;
};

export type AuditLine = {
  id: number;
  at: string;
  actor_id: string;
  /** The person's name, on the supervisor's screens when WorkOS knows them; null for a former member. */
  actor_name?: string | null;
  actor_role: "supervisor" | "admin";
  about: "organization" | "workspace";
  /** null with about "workspace": the "everything else" share. */
  workspace_id: string | null;
  field: string;
  before: unknown;
  after: unknown;
};

/** A model with who serves it and what it costs (dollars per million tokens; null when the model has no price, which is not free). */
export type ModelInfo = { name: string; /** The provider's own id (claude-haiku-5-5); null for a model made by hand. */ model_id?: string | null; provider: string | null; input_per_million_usd: number | null; output_per_million_usd: number | null };

export type SupervisorLimits = {
  tenant_id: string;
  name: string | null;
  limits: OrganizationLimits;
  status: BudgetStatus;
  shares: ShareLine[];
  allocated_usd: number;
  over_allocated: boolean;
  available_models: string[];
  /** The same models with provider and price (absent from an API that predates it). */
  models?: ModelInfo[];
  /** The models organizations get when they have no list of their own; null is every model. */
  platform_default_models: string[] | null;
  /** What this organization actually gets: its own list, else the platform default, else null (every model). */
  effective_models: string[] | null;
  updated_at: string | null;
  updated_by: string;
  audit: AuditLine[];
};

export type OrgBudget = {
  limits: OrganizationLimits;
  status: BudgetStatus;
  shares: ShareLine[];
  allocated_usd: number;
  /** The models the organization may use; null is every model the platform offers. */
  effective_models: string[] | null;
  /** What the budget has left to give out; negative when the shares add up to more than the budget. */
  unallocated_usd: number | null;
  over_allocated: boolean;
  audit: AuditLine[];
};

export type LimitsBody = OrganizationLimits;

export type PlatformDefaults = {
  /** null: every model the platform offers. */
  default_models: string[] | null;
  available_models: string[];
  /** The same models with provider id, provider and price (absent from an API that predates it). */
  models?: ModelInfo[];
  /** Organizations with a list of their own; every other organization follows the default. */
  organizations_with_own_list: number;
  audit: AuditLine[];
};

/** A list of models in words; null is "every model". */
const sameName = (name: string): string => name;

export const modelsText = (models: string[] | null, labelOf: (name: string) => string = sameName): string => (models === null ? "every model the platform offers" : models.map(labelOf).join(", "));

const perMillion = (value: number): string => (value === 0 ? "$0" : value >= 0.01 ? `$${value.toFixed(2)}` : `$${value.toFixed(4)}`);

/** "$0.10 in · $0.50 out per 1M tokens", "No price set" for a model that has none, or "" when nothing is known about it. */
export function priceText(info: ModelInfo | undefined): string {
  if (!info) return "";
  if (info.input_per_million_usd === null || info.output_per_million_usd === null) return "No price set";
  if (info.input_per_million_usd === 0 && info.output_per_million_usd === 0) return "Free";
  return `${perMillion(info.input_per_million_usd)} in · ${perMillion(info.output_per_million_usd)} out per 1M tokens`;
}

/** "2 models", "1 model", or "Every model". */
export const modelCount = (models: string[] | null): string => (models === null ? "Every model" : `${models.length} ${models.length === 1 ? "model" : "models"}`);

export const STATE_LABEL: Record<BudgetState, string> = { none: "No budget", ok: "Within budget", warning: "Over 80%", over: "Over budget" };

export const NO_WORKSPACE_SHARE = "Everything else";
export const NO_WORKSPACE_SHARE_NOTE = "Personal chat and questions to the whole organization's documents";

/** A share line's own name. */
export const shareLabel = (line: ShareLine): string => (line.project_id === null ? NO_WORKSPACE_SHARE : line.name ?? `Deleted workspace (${line.project_id.slice(-6)})`);

/** "12.5" or "" -> a number or null (blank means none). NaN, negatives and absurd values are not numbers: returns undefined. */
export function parseAmount(text: string, max = 1_000_000_000): number | null | undefined {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  if (!/^\d+(\.\d{1,4})?$/.test(trimmed)) return undefined;
  const value = Number(trimmed);
  return value <= max ? value : undefined;
}

/** A whole number of at least 1, or null when blank; undefined when it is not one. */
export function parseWhole(text: string): number | null | undefined {
  const trimmed = text.trim().replace(/,/g, "");
  if (trimmed === "") return null;
  if (!/^[1-9]\d{0,9}$/.test(trimmed)) return undefined;
  return Number(trimmed);
}

const FIELD_LABEL: Record<string, string> = {
  monthly_budget_usd: "monthly budget",
  budget_mode: "budget mode",
  tokens_per_minute: "tokens per minute",
  allowed_models: "allowed models",
  default_models: "default models"
};

function shown(field: string, value: unknown, labelOf: (name: string) => string): string {
  if (value === null || value === undefined) return field === "allowed_models" || field === "default_models" ? "every model" : "none";
  if (field === "monthly_budget_usd" || typeof value === "number") return field === "tokens_per_minute" ? Number(value).toLocaleString("en-US") : `$${Number(value).toFixed(2)}`;
  if (Array.isArray(value)) return value.map((item) => labelOf(String(item))).join(", ");
  return String(value);
}

/** One audit line in words: "monthly budget: none to $100.00". */
export function describeChange(line: AuditLine, labelOf: (name: string) => string = sameName): string {
  const label = line.about === "workspace" ? "share" : FIELD_LABEL[line.field] ?? line.field;
  return `${label}: ${shown(line.field, line.before, labelOf)} to ${shown(line.field, line.after, labelOf)}`;
}

export type DefaultsChange = { kind: "added" | "removed" | "both" | "to-selected" | "to-all" | "same"; title: string; added: string[]; removed: string[] };

const asList = (value: unknown): string[] | null => (Array.isArray(value) ? value.map(String) : null);

/** A change to the platform's default models in words a person reads: "Added Haiku_model", "Removed Luna_model", "Switched to
 *  selected models" (with the models it started with), "Switched to all models". Worked out from the lists before and after. */
export function describeDefaultsChange(line: AuditLine, labelOf: (name: string) => string = sameName): DefaultsChange {
  const before = asList(line.before);
  const after = asList(line.after);
  if (before === null && after !== null) return { kind: "to-selected", title: "Switched to selected models", added: after, removed: [] };
  if (before !== null && after === null) return { kind: "to-all", title: "Switched to all models", added: [], removed: [] };
  if (before === null || after === null) return { kind: "same", title: "Saved with no change", added: [], removed: [] };
  const added = after.filter((model) => !before.includes(model));
  const removed = before.filter((model) => !after.includes(model));
  if (added.length > 0 && removed.length > 0) return { kind: "both", title: `Added ${added.map(labelOf).join(", ")}; removed ${removed.map(labelOf).join(", ")}`, added, removed };
  if (added.length > 0) return { kind: "added", title: `Added ${added.map(labelOf).join(", ")}`, added, removed };
  if (removed.length > 0) return { kind: "removed", title: `Removed ${removed.map(labelOf).join(", ")}`, added, removed };
  return { kind: "same", title: "Saved with no change", added, removed };
}

/** Who made a change: their name with their role beside it, or, for a person WorkOS no longer has, the role with the end of the id
 *  (an id alone says nothing to a reader, but the end of it tells two former members apart). */
export function changedBy(line: AuditLine): { primary: string; secondary: string } {
  const role = line.actor_role === "supervisor" ? "Platform supervisor" : "Administrator";
  return line.actor_name ? { primary: line.actor_name, secondary: role } : { primary: role, secondary: `former member ${line.actor_id.slice(-6)}` };
}
